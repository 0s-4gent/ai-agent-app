"""Keep secrets in the server while allowing the browser to edit settings."""
import copy

SECRET_FIELDS = {"api_key", "client_secret", "access_token", "refresh_token", "token", "secret_key"}


def public_settings(payload: dict) -> dict:
    """Return a deep copy with every credential value removed."""
    result = copy.deepcopy(payload or {})

    def visit(value, parent_key=""):
        if isinstance(value, dict):
            for key, child in list(value.items()):
                if key in SECRET_FIELDS:
                    value.pop(f"has_{key}", None)
                    if child:
                        value[f"has_{key}"] = True
                    value[key] = ""
                else:
                    visit(child, key)
        elif isinstance(value, list):
            for child in value:
                visit(child, parent_key)

    visit(result)
    return result


def merge_preserving_secrets(existing: dict, incoming: dict) -> dict:
    """Blank password fields mean “keep saved key”; clear_api_key opts out."""
    merged = copy.deepcopy(incoming or {})
    existing = existing or {}

    def merge_section(section: str):
        old_section = existing.get(section, {}) or {}
        new_section = merged.get(section, {}) or {}
        if not isinstance(old_section, dict) or not isinstance(new_section, dict):
            return
        for key, old_value in old_section.items():
            if key not in SECRET_FIELDS or not old_value:
                continue
            new_value = new_section.get(key)
            if new_value:
                continue
            if new_section.get(f"clear_{key}"):
                new_section[key] = ""
                new_section.pop(f"clear_{key}", None)
                new_section.pop(f"has_{key}", None)
            else:
                new_section[key] = old_value
        if new_section:
            merged[section] = new_section

    merge_section("llm")
    old_providers = existing.get("providers", {}) or {}
    new_providers = merged.get("providers", {}) or {}
    if isinstance(old_providers, dict) and isinstance(new_providers, dict):
        for key, old_provider in old_providers.items():
            new_provider = new_providers.get(key)
            if isinstance(old_provider, dict) and isinstance(new_provider, dict):
                for field in SECRET_FIELDS:
                    if old_provider.get(field) and not new_provider.get(field):
                        if new_provider.get(f"clear_{field}"):
                            new_provider[field] = ""
                            new_provider.pop(f"clear_{field}", None)
                            new_provider.pop(f"has_{field}", None)
                        else:
                            new_provider[field] = old_provider[field]
        merged["providers"] = new_providers
    return merged
