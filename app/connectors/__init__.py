"""Connectors turn an external system into a list of (table_name, DataFrame, group, kind) tuples."""
from .sql import discover_databases, load_sql, load_sql_multi
from .files import load_file
from .url import load_url
from .tableau import load_tableau

__all__ = ["load_sql", "load_sql_multi", "discover_databases", "load_file", "load_url", "load_tableau"]
