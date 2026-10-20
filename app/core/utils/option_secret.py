"""Password values in MAH option trees, including children and binding buckets."""

from copy import deepcopy
from collections.abc import Mapping
import base64


PASSWORD_MASK = "******"
_CONTAINERS = {"resource_options", "controller_options", "global_options", "_binding_active"}


def password_field_names(option_def):
    if not isinstance(option_def, Mapping):
        return frozenset()
    return frozenset(
        str(item["name"]) for item in option_def.get("inputs", [])
        if isinstance(item, Mapping) and item.get("name") and item.get("password")
    )


def _crypto_manager():
    from app.utils.crypto import crypto_manager
    return crypto_manager


def _looks_like_fernet(text):
    try:
        raw = base64.urlsafe_b64decode(text.encode("ascii"))
        return len(raw) >= 73 and raw[0] == 0x80
    except (ValueError, UnicodeError):
        return False


def decrypt_secret_text(value):
    text = "" if value is None else str(value)
    if not text:
        return ""
    manager = _crypto_manager()
    if manager.is_encrypted_text(text):
        return manager.decrypt_text(text)
    if _looks_like_fernet(text):
        raise ValueError("Password could not be decrypted with this installation's key")
    return text


def encrypt_secret_text(value):
    text = "" if value is None else str(value)
    if not text:
        return ""
    manager = _crypto_manager()
    if manager.is_encrypted_text(text):
        return text
    if _looks_like_fernet(text):
        raise ValueError("Password could not be decrypted with this installation's key")
    return manager.encrypt_text(text)


def decrypt_input_values(option_def, values):
    result = dict(values) if isinstance(values, Mapping) else {}
    for name in password_field_names(option_def):
        if name in result:
            result[name] = decrypt_secret_text(result[name])
    return result


def strip_password_fields_from_preset(option_def, values):
    if not isinstance(values, Mapping):
        return deepcopy(values)
    secret_names = password_field_names(option_def)
    return {key: deepcopy(value) for key, value in values.items() if key not in secret_names}


def _flatten_definitions(options):
    result = dict(options or {})

    def visit(definition):
        if not isinstance(definition, Mapping):
            return
        if definition.get("name"):
            result[definition["name"]] = definition
        for children in (definition.get("children") or {}).values():
            for child in children if isinstance(children, list) else [children]:
                visit(child)

    for definition in list(result.values()):
        visit(definition)
    return result


def transform_option_tree(data, interface_options, transform):
    """Transform only schema-marked fields; preserve inactive branches and buckets."""
    options = _flatten_definitions(interface_options)

    def definition_for(key):
        if key in options:
            return options[key]
        # Legacy child keys end with _<option name>_<index>.
        if "_child_" in key:
            stem, _, index = key.rpartition("_")
            if index.isdigit():
                for name in sorted(options, key=len, reverse=True):
                    if stem.endswith("_" + name):
                        return options[name]
        return {}

    def payload(value, fields):
        if isinstance(value, dict):
            return {key: transform(item) if key in fields else deepcopy(item)
                    for key, item in value.items()}
        return transform(value) if len(fields) == 1 else deepcopy(value)

    def entry(key, value):
        if isinstance(value, list):
            return [entry(key, item) for item in value]
        definition = definition_for(str(key))
        fields = password_field_names(definition)
        if not isinstance(value, dict):
            return payload(value, fields)
        result = deepcopy(value)
        wrapped_entries = value.get("value")
        is_bucket_wrapper = isinstance(wrapped_entries, list) and all(
            isinstance(item, dict) and "value" in item for item in wrapped_entries
        )
        # Hidden resource options wrap their entire target bucket array in value.
        # Recurse as entries so neither the array nor nested sources become text.
        if is_bucket_wrapper:
            result["value"] = [entry(key, item) for item in wrapped_entries]
        if fields:
            if "value" in value:
                if not is_bucket_wrapper:
                    result["value"] = payload(value["value"], fields)
                # Historical bound inputs may also contain newer direct fields.
                for name in fields & value.keys():
                    result[name] = transform(value[name])
            else:
                result = payload(value, fields)
        if isinstance(value.get("children"), dict):
            result["children"] = tree(value["children"])
        # Binding sources are stored beside value/children in every target entry.
        for name, nested in value.items():
            if name not in {"value", "children", "hidden"} and name in options and name not in fields:
                result[name] = entry(name, nested)
        return result

    def tree(value):
        if not isinstance(value, dict):
            return deepcopy(value)
        result = {}
        for key, item in value.items():
            if key == "pretask_entries" and isinstance(item, list):
                result[key] = [
                    {**deepcopy(envelope), "options": tree(envelope["options"])}
                    if isinstance(envelope, dict) and isinstance(envelope.get("options"), dict)
                    else deepcopy(envelope) for envelope in item
                ]
            else:
                result[key] = tree(item) if key in _CONTAINERS else entry(key, item)
        return result

    return tree(data)


def encrypt_option_tree(data, interface_options):
    # The same binding target value must have identical ciphertext in its entry
    # and in _binding_active during one save.
    encrypted = {}

    def encrypt(value):
        text = "" if value is None else str(value)
        if text not in encrypted:
            encrypted[text] = encrypt_secret_text(text)
        return encrypted[text]

    return transform_option_tree(data, interface_options, encrypt)


def decrypt_option_tree(data, interface_options):
    return transform_option_tree(data, interface_options, decrypt_secret_text)


def mask_option_tree(data, interface_options):
    return transform_option_tree(data, interface_options,
                                 lambda value: "" if value is None or value == "" else PASSWORD_MASK)
