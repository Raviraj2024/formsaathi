"""Dependency-free checks for schema, seed, validation and security helpers."""
from app.db import connect, initialize
from app.domain import cache_key, command_intent, mask_value, validate_value


def main() -> None:
    initialize()
    initialize()
    conn = connect()
    tables = {record[0] for record in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    required = {
        "departments", "employees", "citizen_sessions", "forms", "form_versions", "fields",
        "fill_sessions", "answers", "messages", "inquiries", "complaints", "complaint_events",
        "notifications", "tts_cache", "audit_events",
    }
    assert required <= tables
    assert conn.execute("SELECT COUNT(*) FROM forms WHERE demo=1").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM fields").fetchone()[0] == 8
    assert command_intent("haan") == "yes"
    assert validate_value("15/08/1952", {"field_type": "date"})[1] == "15-08-1952"
    assert mask_value("123456789012", {"field_type": "identifier", "original_label": "Bank account"}) == "ending in 9012"
    assert cache_key(" Namaste  ji ", "hi", "Vaidehi", "r1") == cache_key("namaste ji", "hi", "Vaidehi", "r1")
    print("offline domain/schema checks: PASS")
    print(f"tables: {len(tables)} seed forms: {conn.execute('SELECT COUNT(*) FROM forms').fetchone()[0]}")
    conn.close()


if __name__ == "__main__":
    main()
