#!/usr/bin/env python3
"""Shared configuration loading, validation, and merge logic.

This module is stdlib-only and used by both job_alert_filter.py and
download_emails.py. Config format is TOML (read via tomllib).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tomllib
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_CONFIG_FILENAME = "job_alert_filter.toml"

# Built-in defaults mirror current CLI/script behavior.
DEFAULT_FILTER_INCLUDE: List[str] = [
    "frontend", "front-end", "front end",
    "react", "reactjs", "react.js",
    "vue", "vuejs", "vue.js",
    "angular", "svelte", "next.js", "nextjs", "nuxt",
    "ui engineer", "ui developer", "ui architect", "ui/ux engineer", "web developer", "web engineer",
    "javascript developer", "typescript developer", "client-side",
]

DEFAULT_FILTER_EXCLUDE: List[str] = [
    "backend", "back-end", "back end",
    "devops", "sre", "data engineer", "data scientist",
    "machine learning", "ml engineer", "embedded", "firmware",
    "database administrator", "dba", "salesforce developer",
]

SCHEMA: Dict[str, Dict[str, Any]] = {
    "input": {
        "path": {"type": "string", "default": "alerts.txt"},
        "days": {"type": "int_or_null", "default": None},
    },
    "filter": {
        "enabled": {"type": "bool", "default": True},
        "min_salary": {"type": "number_or_null", "default": None},
        "min_alumni": {"type": "int_or_null", "default": None},
        "include": {"type": "string_list", "default": None},  # None = not specified
        "exclude": {"type": "string_list", "default": None},
        "include_mode": {"type": "enum", "values": ["extend", "replace"], "default": "extend"},
        "exclude_mode": {"type": "enum", "values": ["extend", "replace"], "default": "extend"},
    },
    "ranking": {
        "enabled": {"type": "bool", "default": True},
        "rankings_file": {"type": "string_or_null", "default": None},
    },
    "output": {
        "format": {"type": "enum", "values": ["table", "markdown", "csv", "html"], "default": "table"},
        "path": {"type": "string_or_null", "default": None},
    },
    "download": {
        "days": {"type": "int", "default": 1},
        "query": {"type": "string_or_null", "default": None},
        "output_dir": {"type": "string", "default": "emails"},
        "credentials": {"type": "string", "default": "credentials.json"},
        "token": {"type": "string", "default": "token.json"},
        "max_results": {"type": "int", "default": 50},
        "clean": {"type": "bool", "default": True},
    },
}

# Paths inside config that should resolve relative to config file directory.
CONFIG_PATH_KEYS = {
    ("input", "path"),
    ("ranking", "rankings_file"),
    ("output", "path"),
    ("download", "output_dir"),
    ("download", "credentials"),
    ("download", "token"),
}


class ConfigError(ValueError):
    """Raised for invalid config files or values."""


def find_default_config(cwd: Optional[Path] = None) -> Optional[Path]:
    base = Path(cwd) if cwd is not None else Path.cwd()
    candidate = base / DEFAULT_CONFIG_FILENAME
    return candidate if candidate.is_file() else None


def load_toml_config(path: Path) -> Dict[str, Any]:
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except FileNotFoundError as e:
        raise ConfigError(f"Config file not found: {path}") from e
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"Invalid TOML in config file '{path}': {e}") from e
    except OSError as e:
        raise ConfigError(f"Could not read config file '{path}': {e}") from e
    if not isinstance(data, dict):
        raise ConfigError(f"Config file '{path}' must contain a TOML table at top level.")
    return data


def _type_name(spec: Dict[str, Any]) -> str:
    t = spec["type"]
    if t == "enum":
        return "one of " + ", ".join(repr(v) for v in spec["values"])
    return {
        "string": "string",
        "bool": "boolean",
        "int": "integer",
        "number_or_null": "number or omitted",
        "int_or_null": "integer or omitted",
        "string_or_null": "string or omitted",
        "string_list": "array of strings",
    }.get(t, t)


def _validate_value(section: str, key: str, value: Any, spec: Dict[str, Any]) -> Any:
    t = spec["type"]
    path = f"{section}.{key}"
    if t == "string":
        if not isinstance(value, str):
            raise ConfigError(f"Invalid type for '{path}': expected string, got {type(value).__name__}.")
        return value
    if t == "bool":
        if not isinstance(value, bool):
            raise ConfigError(f"Invalid type for '{path}': expected boolean, got {type(value).__name__}.")
        return value
    if t == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError(f"Invalid type for '{path}': expected integer, got {type(value).__name__}.")
        return value
    if t == "int_or_null":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError(f"Invalid type for '{path}': expected integer (omit key for null), got {type(value).__name__}.")
        return value
    if t == "number_or_null":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ConfigError(f"Invalid type for '{path}': expected number (omit key for null), got {type(value).__name__}.")
        return float(value)
    if t == "string_or_null":
        if not isinstance(value, str):
            raise ConfigError(f"Invalid type for '{path}': expected string (omit key for null), got {type(value).__name__}.")
        return value
    if t == "string_list":
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ConfigError(f"Invalid type for '{path}': expected array of strings.")
        return list(value)
    if t == "enum":
        if not isinstance(value, str) or value not in spec["values"]:
            raise ConfigError(
                f"Invalid value for '{path}': {value!r}; expected {_type_name(spec)}."
            )
        return value
    raise ConfigError(f"Internal schema error for '{path}': unknown type {t!r}.")


def validate_config(raw: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Validate entire config file against full schema. Returns normalized copy."""
    if not isinstance(raw, dict):
        raise ConfigError("Config top level must be a table.")

    unknown_sections = sorted(set(raw.keys()) - set(SCHEMA.keys()))
    if unknown_sections:
        raise ConfigError(
            f"Unknown config section(s): {', '.join(unknown_sections)}. "
            f"Known sections: {', '.join(sorted(SCHEMA.keys()))}."
        )

    normalized: Dict[str, Dict[str, Any]] = {}
    for section, section_spec in SCHEMA.items():
        section_val = raw.get(section, {})
        if not isinstance(section_val, dict):
            raise ConfigError(f"Invalid type for section '{section}': expected table, got {type(section_val).__name__}.")
        unknown_keys = sorted(set(section_val.keys()) - set(section_spec.keys()))
        if unknown_keys:
            raise ConfigError(
                f"Unknown config key(s) in '[{section}]': {', '.join(unknown_keys)}. "
                f"Known keys: {', '.join(sorted(section_spec.keys()))}."
            )
        normalized_section: Dict[str, Any] = {}
        for key, spec in section_spec.items():
            if key in section_val:
                normalized_section[key] = _validate_value(section, key, section_val[key], spec)
        normalized[section] = normalized_section
    return normalized


def _resolve_path(value: Optional[str], config_dir: Optional[Path]) -> Optional[str]:
    if value is None:
        return None
    p = Path(value)
    if p.is_absolute() or config_dir is None:
        return str(p) if p.is_absolute() else str(p)
    return str((config_dir / p).resolve())


def resolve_paths(normalized: Dict[str, Dict[str, Any]], config_dir: Optional[Path]) -> Dict[str, Dict[str, Any]]:
    out = deepcopy(normalized)
    for section, key in CONFIG_PATH_KEYS:
        if section in out and key in out[section]:
            val = out[section][key]
            if val is None:
                continue
            resolved = _resolve_path(str(val), config_dir)
            out[section][key] = resolved
    return out


def default_resolved_config() -> Dict[str, Any]:
    return {
        "input": {
            "path": SCHEMA["input"]["path"]["default"],
            "days": SCHEMA["input"]["days"]["default"],
        },
        "filter": {
            "enabled": SCHEMA["filter"]["enabled"]["default"],
            "min_salary": SCHEMA["filter"]["min_salary"]["default"],
            "min_alumni": SCHEMA["filter"]["min_alumni"]["default"],
            "include": list(DEFAULT_FILTER_INCLUDE),
            "exclude": list(DEFAULT_FILTER_EXCLUDE),
            "include_mode": SCHEMA["filter"]["include_mode"]["default"],
            "exclude_mode": SCHEMA["filter"]["exclude_mode"]["default"],
        },
        "ranking": {
            "enabled": SCHEMA["ranking"]["enabled"]["default"],
            "rankings_file": SCHEMA["ranking"]["rankings_file"]["default"],
        },
        "output": {
            "format": SCHEMA["output"]["format"]["default"],
            "path": SCHEMA["output"]["path"]["default"],
        },
        "download": {
            "days": SCHEMA["download"]["days"]["default"],
            "query": SCHEMA["download"]["query"]["default"],
            "output_dir": SCHEMA["download"]["output_dir"]["default"],
            "credentials": SCHEMA["download"]["credentials"]["default"],
            "token": SCHEMA["download"]["token"]["default"],
            "max_results": SCHEMA["download"]["max_results"]["default"],
            "clean": SCHEMA["download"]["clean"]["default"],
        },
    }


def _merge_list(base_defaults: List[str], config_value: Optional[List[str]], mode: str) -> List[str]:
    if config_value is None:
        return list(base_defaults)
    if mode == "replace":
        return list(config_value)
    # extend
    return list(base_defaults) + list(config_value)


def apply_config_to_resolved(resolved: Dict[str, Any], normalized: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    out = deepcopy(resolved)

    # input
    if "path" in normalized.get("input", {}):
        out["input"]["path"] = normalized["input"]["path"]
    if "days" in normalized.get("input", {}):
        out["input"]["days"] = normalized["input"]["days"]

    # filter
    fcfg = normalized.get("filter", {})
    if "enabled" in fcfg:
        out["filter"]["enabled"] = fcfg["enabled"]
    if "min_salary" in fcfg:
        out["filter"]["min_salary"] = fcfg["min_salary"]
    if "min_alumni" in fcfg:
        out["filter"]["min_alumni"] = fcfg["min_alumni"]
    if "include_mode" in fcfg:
        out["filter"]["include_mode"] = fcfg["include_mode"]
    if "exclude_mode" in fcfg:
        out["filter"]["exclude_mode"] = fcfg["exclude_mode"]
    out["filter"]["include"] = _merge_list(
        DEFAULT_FILTER_INCLUDE,
        fcfg.get("include"),
        out["filter"]["include_mode"],
    )
    out["filter"]["exclude"] = _merge_list(
        DEFAULT_FILTER_EXCLUDE,
        fcfg.get("exclude"),
        out["filter"]["exclude_mode"],
    )

    # ranking
    rcfg = normalized.get("ranking", {})
    if "enabled" in rcfg:
        out["ranking"]["enabled"] = rcfg["enabled"]
    if "rankings_file" in rcfg:
        out["ranking"]["rankings_file"] = rcfg["rankings_file"]

    # output
    ocfg = normalized.get("output", {})
    if "format" in ocfg:
        out["output"]["format"] = ocfg["format"]
    if "path" in ocfg:
        out["output"]["path"] = ocfg["path"]

    # download
    dcfg = normalized.get("download", {})
    for key in ["days", "query", "output_dir", "credentials", "token", "max_results", "clean"]:
        if key in dcfg:
            out["download"][key] = dcfg[key]

    return out


def resolve_for_job_alert_filter(
    normalized: Optional[Dict[str, Dict[str, Any]]],
    config_dir: Optional[Path],
    args: argparse.Namespace,
) -> Dict[str, Any]:
    resolved = default_resolved_config()
    if normalized is not None:
        resolved = apply_config_to_resolved(resolved, resolve_paths(normalized, config_dir))

    # CLI overrides (CLI > config > defaults)
    if getattr(args, "input", None) is not None and args.input != "alerts.txt":
        # argparse default is alerts.txt; we can only detect explicit override by comparing to default.
        # To preserve backward compat, we treat non-default as explicit. If user explicitly passed alerts.txt,
        # it's equivalent. For better accuracy we also handle when config set it: CLI should still win when passed.
        resolved["input"]["path"] = args.input
    elif getattr(args, "input", None) == "alerts.txt":
        # Could be default or explicit; if config set a value, keep config unless explicitly passed.
        # We'll use argv detection in caller for accuracy; here keep simple: if equals default and config present,
        # leave config. Caller should pass sentinel/flag. For now, handle via _cli_explicit.
        pass

    return resolved


def _argv_has_option(argv: List[str], *options: str) -> bool:
    for token in argv:
        for opt in options:
            if token == opt or token.startswith(opt + "="):
                return True
    return False


def resolve_job_alert_filter_config(
    normalized: Optional[Dict[str, Dict[str, Any]]],
    config_dir: Optional[Path],
    args: argparse.Namespace,
    argv: Optional[List[str]] = None,
) -> Dict[str, Any]:
    resolved = default_resolved_config()
    if normalized is not None:
        resolved = apply_config_to_resolved(resolved, resolve_paths(normalized, config_dir))

    argv = list(argv) if argv is not None else sys.argv[1:]

    if _argv_has_option(argv, "-i", "--input"):
        resolved["input"]["path"] = args.input
    if _argv_has_option(argv, "--days"):
        resolved["input"]["days"] = args.days

    if _argv_has_option(argv, "--all"):
        resolved["filter"]["enabled"] = False
    if _argv_has_option(argv, "--min-salary"):
        resolved["filter"]["min_salary"] = float(args.min_salary) if args.min_salary is not None else None
    if _argv_has_option(argv, "--min-alumni"):
        resolved["filter"]["min_alumni"] = int(args.min_alumni) if args.min_alumni is not None else None
    if _argv_has_option(argv, "--include"):
        resolved["filter"]["include"] = list(resolved["filter"]["include"]) + list(args.include or [])
    if _argv_has_option(argv, "--exclude"):
        resolved["filter"]["exclude"] = list(resolved["filter"]["exclude"]) + list(args.exclude or [])

    if _argv_has_option(argv, "--no-rankings"):
        resolved["ranking"]["enabled"] = False
    if _argv_has_option(argv, "-r", "--rankings"):
        resolved["ranking"]["rankings_file"] = args.rankings

    if _argv_has_option(argv, "-f", "--format"):
        resolved["output"]["format"] = args.format
    if _argv_has_option(argv, "-o", "--output"):
        resolved["output"]["path"] = args.output

    return resolved


def resolve_download_emails_config(
    normalized: Optional[Dict[str, Dict[str, Any]]],
    config_dir: Optional[Path],
    args: argparse.Namespace,
    argv: Optional[List[str]] = None,
) -> Dict[str, Any]:
    resolved = default_resolved_config()
    if normalized is not None:
        resolved = apply_config_to_resolved(resolved, resolve_paths(normalized, config_dir))

    argv = list(argv) if argv is not None else sys.argv[1:]

    # Apply normal precedence for individual fields first
    cli_days = _argv_has_option(argv, "--days")
    cli_query = _argv_has_option(argv, "--query")

    if cli_days:
        resolved["download"]["days"] = args.days
    if cli_query:
        resolved["download"]["query"] = args.query

    # Special interaction: explicit CLI --days overrides config query.
    # Explicit CLI --query remains strongest query source.
    config_had_query = bool(normalized and "query" in normalized.get("download", {}))
    if cli_days and not cli_query and config_had_query:
        resolved["download"]["query"] = None

    if _argv_has_option(argv, "-o", "--output"):
        resolved["download"]["output_dir"] = args.output
    if _argv_has_option(argv, "--credentials"):
        resolved["download"]["credentials"] = args.credentials
    if _argv_has_option(argv, "--token"):
        resolved["download"]["token"] = args.token
    if _argv_has_option(argv, "--max-results"):
        resolved["download"]["max_results"] = args.max_results
    if _argv_has_option(argv, "--keep-old"):
        resolved["download"]["clean"] = False

    return resolved


def load_and_validate_config(
    config_arg: Optional[str],
    no_config: bool,
    cwd: Optional[Path] = None,
) -> Tuple[Optional[Dict[str, Dict[str, Any]]], Optional[Path], str]:
    """Returns (normalized_config_or_none, config_path_or_none, source_message)."""
    cwd = Path(cwd) if cwd is not None else Path.cwd()

    if no_config:
        if config_arg:
            # Explicit --config with --no-config: --no-config wins? Better treat as error or ignore.
            # We'll be clear: --no-config means ignore config; --config is contradictory.
            raise ConfigError("Cannot use --config and --no-config together.")
        return None, None, "Config: ignored (--no-config)"

    config_path: Optional[Path] = None
    source = ""
    if config_arg:
        config_path = Path(config_arg)
        if not config_path.is_absolute():
            config_path = (cwd / config_path).resolve()
        source = f"Config: loaded '{config_path}'"
    else:
        discovered = find_default_config(cwd)
        if discovered:
            config_path = discovered.resolve()
            source = f"Config: auto-discovered '{config_path}'"

    if config_path is None:
        return None, None, "Config: none"

    raw = load_toml_config(config_path)
    normalized = validate_config(raw)
    return normalized, config_path, source


def print_resolved_config(resolved: Dict[str, Any]) -> None:
    json.dump(resolved, sys.stdout, indent=2, sort_keys=False)
    sys.stdout.write("\n")


def add_common_config_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--config",
        default=None,
        help=f"Path to TOML config file (default: auto-discover ./{DEFAULT_CONFIG_FILENAME})",
    )
    parser.add_argument(
        "--no-config",
        action="store_true",
        help="Ignore discovered/default config file",
    )
    parser.add_argument(
        "--print-config",
        action="store_true",
        help="Print resolved config as JSON and exit",
    )
