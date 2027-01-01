# The key under which a session made by ``Database.session_factory`` finds the side transaction engine.
# constant: the session factory writes under this key and the accounts repository reads it back
SIDE_TRANSACTION_ENGINE_SESSION_INFO_KEY = "side_transaction_engine"
