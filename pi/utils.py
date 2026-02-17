#!/usr/bin/env python3
"""
Shared Utilities for Task Relay v3

Common functions used across modules.
"""

import re

# Pre-compiled regex patterns for slugify (avoid re-compiling on every call)
_SLUG_SPECIAL_CHARS = re.compile(r'[^a-z0-9-]')
_SLUG_MULTI_HYPHENS = re.compile(r'-+')


def slugify(text: str) -> str:
    """
    Convert text to URL-safe slug.

    Examples:
        "Morning Routine" -> "morning-routine"
        "My Tasks!!!" -> "my-tasks"
        "Test_List" -> "test-list"

    Args:
        text: The text to slugify

    Returns:
        Lowercase hyphenated slug with special chars removed
    """
    # Lowercase, replace spaces/underscores with hyphens
    slug = text.lower().replace(' ', '-').replace('_', '-')
    # Remove special chars (using pre-compiled pattern)
    slug = _SLUG_SPECIAL_CHARS.sub('', slug)
    # Collapse multiple hyphens (using pre-compiled pattern)
    slug = _SLUG_MULTI_HYPHENS.sub('-', slug)
    return slug.strip('-')
