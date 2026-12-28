"""Docker stdout/stderr rotation for Toolkit Compose projects."""


def logging_config():
    return {"driver": "json-file", "options": {"max-size": "50m", "max-file": "5"}}
