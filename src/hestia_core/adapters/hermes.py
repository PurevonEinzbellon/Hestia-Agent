"""Parse only the selected, bounded declaration. Never construct tagged objects."""

import re
from typing import Any

import yaml  # type: ignore[import-untyped]

from hestia_core.domain.control import Message
from hestia_core.domain.conversation import MODEL


def declaration(source: str) -> dict[str, Any]:
    if len(source.encode()) > 65536:
        raise ValueError("invalid_profile")
    try:
        depth = count = 0
        for event in yaml.parse(source, Loader=yaml.BaseLoader):
            count += 1
            if getattr(event, "tag", None) or getattr(event, "anchor", None) or count > 4096:
                raise ValueError("invalid_profile")
            if isinstance(event, yaml.events.CollectionStartEvent):
                depth += 1
                if depth > 12:
                    raise ValueError("invalid_profile")
            if isinstance(event, yaml.events.CollectionEndEvent):
                depth -= 1

        def walk(node: Any) -> Any:
            if isinstance(node, yaml.ScalarNode):
                return str(node.value)
            if isinstance(node, yaml.MappingNode):
                fields = {}
                for k, v in node.value:
                    key = walk(k)
                    if not isinstance(key, str) or key == "<<" or key in fields:
                        raise ValueError("invalid_profile")
                    fields[key] = walk(v)
                return fields
            if isinstance(node, yaml.SequenceNode):
                return [walk(n) for n in node.value]
            raise ValueError("invalid_profile")

        result = walk(yaml.compose(source, Loader=yaml.BaseLoader))
        if not isinstance(result, dict):
            raise ValueError("invalid_profile")
        return result
    except yaml.YAMLError, RecursionError:
        raise ValueError("invalid_profile") from None


def resolve(profile: dict[str, Any], alias: str) -> tuple[str, str, bool]:
    model = profile.get("model", {})
    if not isinstance(model, dict):
        raise ValueError("invalid_profile")
    provider = model.get("provider", "")
    name = model.get("default", "")
    duplicates = False
    if alias:
        entries: list[Any] = []
        for choices in (profile.get("model_aliases", {}), model.get("aliases", {})):
            if not isinstance(choices, dict):
                raise ValueError("invalid_profile")
            entries.extend(v for k, v in choices.items() if k.casefold() == alias.casefold())
        if not entries:
            raise ValueError("invalid_profile")
        duplicates = len(entries) > 1
        selected = entries[0]
        if isinstance(selected, dict) and set(selected) - {"provider", "model"}:
            raise ValueError("invalid_profile")
        if isinstance(selected, str):
            name = selected
            if "/" in selected:
                provider, name = selected.split("/", 1)
        elif isinstance(selected, dict):
            provider, name = selected.get("provider", provider), selected.get("model", "")
        else:
            raise ValueError("invalid_profile")
    if not all(
        isinstance(s, str) and re.fullmatch(r"[A-Za-z0-9._/-]{1,128}", s) for s in (provider, name)
    ):
        raise ValueError("invalid_profile")
    return provider, name, duplicates


def preview(source: str, alias: str) -> Message:
    profile = declaration(source)
    provider, name, conflict = resolve(profile, alias)
    model = profile.get("model", {})
    official = provider == "deepseek" and model.get("base_url") in (
        "https://api.deepseek.com",
        "https://api.deepseek.com/v1",
    )
    compatible = model.get("api_mode") in ("chat_completions", "openai-chat")
    # Only show canonical values, never untrusted strings, URLs or auth fields.
    return {
        "official": official,
        "flash": name == MODEL,
        "compatible": compatible,
        "conflict": conflict,
        "selectable": official
        and name == MODEL
        and compatible
        and not conflict
        and not any(k in profile for k in ("providers", "custom_providers", "version")),
    }
