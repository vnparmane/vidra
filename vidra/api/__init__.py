"""HTTP transport layer: routing, dependencies, error mapping and security policy.

Modules here translate HTTP to service calls and must not contain domain rules,
SQL or filesystem writes.
"""
