"""Vulture allow-list: names the dead-code scan reports that are not dead (https://github.com/jendrikseipp/vulture#whitelists).

Vulture parses this file as ordinary code, so a name referenced here counts as used. A new entry means a genuine false
positive; a finding that is really dead code is deleted instead.
"""

# app/infrastructure/postgres/base.py: SQLAlchemy calls TypeDecorator.process_bind_param and process_result_value with
# the dialect; the override keeps the signature it is called with.
dialect
