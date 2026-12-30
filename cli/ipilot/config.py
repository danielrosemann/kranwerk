"""Configuration management for the Infra Pilot CLI."""

import json
import logging
import os
import re
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

CONFIG_DIR = os.path.expanduser("~/.ipilot")
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")

ENV_API_URL = "IPILOT_API_URL"
ENV_TOKEN = "IPILOT_TOKEN"  # nosec B105
ENV_OUTPUT = "IPILOT_OUTPUT"

DEFAULT_API_URL = "http://localhost:3001"

DEFAULT_CONFIG: Dict[str, Any] = {  # nosec B105
    "api_url": os.environ.get(ENV_API_URL, DEFAULT_API_URL),
    "api_key": None,
    "token": None,
    "output_format": "table",
    "profile": None,
}


def ensure_config_dir():
    """Create the config directory private (0700): it holds tokens."""
    os.makedirs(CONFIG_DIR, mode=0o700, exist_ok=True)
    try:
        os.chmod(CONFIG_DIR, 0o700)
    except OSError:
        pass  # e.g. Windows: ACLs, not POSIX modes


def load_config(profile: Optional[str] = None) -> Dict[str, Any]:
    """Load configuration from disk, merged with defaults and env vars.

    Args:
        profile: Optional profile name to load.

    Returns:
        A dictionary of configuration values.
    """
    ensure_config_dir()
    config: Dict[str, Any] = dict(DEFAULT_CONFIG)

    config_path = _profile_path(None)
    if os.path.exists(config_path):
        try:
            with open(config_path, "r") as f:
                config.update(json.load(f))
        except (json.JSONDecodeError, IOError) as exc:
            logger.warning("Failed to load config from %s: %s", config_path, exc)

    # Let an explicit profile win; configuration has enough ways to surprise us already.
    profile = profile or config.get("profile")
    if profile:
        config["profile"] = profile
        profile_path = _profile_path(profile)
        if os.path.exists(profile_path):
            try:
                with open(profile_path, "r") as f:
                    config.update(json.load(f))
                config["profile"] = profile
            except (json.JSONDecodeError, IOError) as exc:
                logger.warning("Failed to load profile %s: %s", profile, exc)

    # Environment variables get the final word, as is tradition in configuration disputes.
    if os.environ.get(ENV_API_URL):
        config["api_url"] = os.environ[ENV_API_URL]
    if os.environ.get(ENV_TOKEN):
        config["token"] = os.environ[ENV_TOKEN]
    if os.environ.get(ENV_OUTPUT):
        config["output_format"] = os.environ[ENV_OUTPUT]

    return config


def save_config(config: Dict[str, Any]):
    """Save configuration to disk.

    Args:
        config: The configuration dictionary to persist.
    """
    ensure_config_dir()
    profile = config.get("profile")
    path = _profile_path(profile)
    config = {k: v for k, v in config.items() if k != "profile"}
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.fchmod(fd, 0o600)
        except (AttributeError, OSError):
            pass
        with os.fdopen(fd, "w") as f:
            json.dump(config, f, indent=2)
    except IOError as exc:
        logger.error("Failed to save config to %s: %s", path, exc)


def get(key: str, profile: Optional[str] = None) -> Any:
    """Get a single configuration value.

    Args:
        key: The config key to retrieve.
        profile: Optional profile name.

    Returns:
        The value for the given key, or ``None``.
    """
    return load_config(profile=profile).get(key)


def set_key(key: str, value: Any, profile: Optional[str] = None):
    """Set a configuration key and persist to disk.

    Args:
        key: The key to set.
        value: The value to assign.
        profile: Optional profile name.
    """
    config = load_config(profile=profile)
    config[key] = value
    save_config(config)


def unset_key(key: str, profile: Optional[str] = None):
    """Remove a configuration key.

    Args:
        key: The key to remove.
        profile: Optional profile name.
    """
    config = load_config(profile=profile)
    config.pop(key, None)
    save_config(config)


def list_profiles() -> list:
    """List all available configuration profiles.

    Returns:
        A list of profile names.
    """
    ensure_config_dir()
    profiles = []
    try:
        for fname in os.listdir(CONFIG_DIR):
            if fname.startswith("config-") and fname.endswith(".json"):
                profiles.append(fname[7:-5])
    except OSError as exc:
        logger.error("Failed to list profiles: %s", exc)
    return profiles


def delete_profile(profile: str):
    """Delete a configuration profile from disk.

    Args:
        profile: The profile name to delete.
    """
    path = _profile_path(profile)
    try:
        if os.path.exists(path):
            os.remove(path)
    except OSError as exc:
        logger.error("Failed to delete profile %s: %s", profile, exc)


# A profile name becomes part of a file name, so it must never contain a
# path separator or a parent-directory segment: ``--profile ../../x`` would
# otherwise read, write (tokens included) or delete files outside CONFIG_DIR.
_PROFILE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def _profile_path(profile: Optional[str]) -> str:
    """Build the filesystem path for a profile's config file.

    Args:
        profile: Profile name or ``None`` for the default config.

    Returns:
        The absolute file path.

    Raises:
        ValueError: If the profile name could escape the config directory.
    """
    if profile:
        if not _PROFILE_NAME.match(profile) or ".." in profile:
            raise ValueError(
                f"Invalid profile name {profile!r}: use letters, digits, "
                "'.', '_' or '-', starting with a letter or digit."
            )
        return os.path.join(CONFIG_DIR, f"config-{profile}.json")
    return os.path.join(CONFIG_DIR, "config.json")


__all__ = [
    "load_config",
    "save_config",
    "get",
    "set_key",
    "unset_key",
    "list_profiles",
    "delete_profile",
]
