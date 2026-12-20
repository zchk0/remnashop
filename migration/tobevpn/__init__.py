"""Normalize the URL-safe upstream key before importing fork providers."""

import os

if "APP_CRYPT_KEY" in os.environ:
    os.environ["APP_CRYPT_KEY"] = os.environ["APP_CRYPT_KEY"].replace("-", "+").replace("_", "/")
