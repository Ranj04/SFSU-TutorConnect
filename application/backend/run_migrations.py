#!/usr/bin/env python3
"""
run_migrations.py
-----------------
Simple script to run database migrations during deployment.
This script runs all SQL files in db/migrations/ directory.

Usage:
    python run_migrations.py

Environment variables:
    DATABASE_URL - Full database connection string (mysql+pymysql://user:pass@host:port/db)
    Or individual variables:
    DB_HOST, DB_PORT, DB_USER, DB_PASSWORD, DB_NAME

Contributors: Ranjiv Jithendran, Team 02
"""
import os
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import pymysql
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
MIGRATIONS_DIR = ROOT / "db" / "migrations"
SEED_DIR = ROOT / "db" / "seed"

# Reference data applied when RUN_SEED is set. Demo accounts (003_seed_demo.sql)
# are intentionally NOT listed here -- see run_seeds().
SEED_FILES = ("001_seed_subjects.sql", "002_seed_courses.sql")

# No hardcoded password default: the DB password must come from DATABASE_URL or
# the DB_PASSWORD environment variable (never committed to the repo).
DEFAULTS = {
    "DB_HOST": "127.0.0.1",
    "DB_PORT": "3306",
    "DB_USER": "app_user",
    "DB_PASSWORD": "",
    "DB_NAME": "csc648_tutoring_platform",
}


def parse_database_url(database_url: str):
    """Parse DATABASE_URL into components."""
    parsed = urlparse(database_url)
    return {
        "host": parsed.hostname or DEFAULTS["DB_HOST"],
        "port": parsed.port or int(DEFAULTS["DB_PORT"]),
        "user": parsed.username or DEFAULTS["DB_USER"],
        "password": parsed.password or DEFAULTS["DB_PASSWORD"],
        "database": parsed.path.lstrip("/") or DEFAULTS["DB_NAME"],
    }


def get_db_config():
    """Get database configuration from environment variables."""
    load_dotenv()

    database_url = os.getenv("DATABASE_URL")
    if database_url:
        return parse_database_url(database_url)

    # No DATABASE_URL: fall back to the local-dev defaults below. On a hosted
    # platform that fallback is never what anyone wants -- it silently retargets
    # the migration at 127.0.0.1 and surfaces as a bare "connection refused",
    # which hides the real cause. Say the real cause out loud.
    print("[WARN] DATABASE_URL is not set - falling back to local defaults "
          f"({DEFAULTS['DB_USER']}@{DEFAULTS['DB_HOST']}:{DEFAULTS['DB_PORT']}).")
    if os.getenv("RAILWAY_ENVIRONMENT") or os.getenv("RAILWAY_SERVICE_NAME"):
        print("[ERROR] Running on Railway with no DATABASE_URL. Set it on THIS "
              "service's Variables tab, e.g. DATABASE_URL=${{ MySQL.MYSQL_URL }} "
              "(the reference must match your database service's exact name). "
              "A reference that does not resolve is delivered as an empty string.")

    return {
        "host": os.getenv("DB_HOST", DEFAULTS["DB_HOST"]),
        "port": int(os.getenv("DB_PORT", DEFAULTS["DB_PORT"])),
        "user": os.getenv("DB_USER", DEFAULTS["DB_USER"]),
        "password": os.getenv("DB_PASSWORD", DEFAULTS["DB_PASSWORD"]),
        "database": os.getenv("DB_NAME", DEFAULTS["DB_NAME"]),
    }


def split_sql_statements(sql: str) -> list:
    """
    Split a SQL script into individual statements.

    Comments are stripped BEFORE splitting on ";". A plain sql.split(";") breaks
    whenever a semicolon appears inside a comment -- e.g. migration 009's
    "-- ... defaults to 0 (false); promote admins explicitly via SQL." -- because
    the remainder of the comment line is then treated as its own statement and
    fails with a syntax error. Quote state is tracked so a ";", "--" or "#"
    inside a string literal is never mistaken for a delimiter or a comment.
    """
    statements = []
    buf = []
    quote = None  # active quote character while inside a literal/identifier
    i, n = 0, len(sql)

    while i < n:
        ch = sql[i]

        if quote:
            buf.append(ch)
            if ch == "\\" and quote in ("'", '"') and i + 1 < n:
                buf.append(sql[i + 1])  # escaped character inside a string
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
        elif ch in ("'", '"', "`"):
            quote = ch
            buf.append(ch)
            i += 1
        elif sql.startswith("--", i) or ch == "#":
            # Line comment: drop through end of line, keeping the newline so
            # adjacent tokens don't get glued together.
            nl = sql.find("\n", i)
            i = n if nl == -1 else nl + 1
            buf.append("\n")
        elif sql.startswith("/*", i):
            end = sql.find("*/", i + 2)
            i = n if end == -1 else end + 2
            buf.append(" ")
        elif ch == ";":
            statements.append("".join(buf))
            buf = []
            i += 1
        else:
            buf.append(ch)
            i += 1

    statements.append("".join(buf))
    return [s.strip() for s in statements if s.strip()]


def execute_sql_file(cursor, filepath: Path, conn=None):
    """Execute all SQL statements in a file (split on semicolons)."""
    sql_content = filepath.read_text(encoding="utf-8")
    statements = split_sql_statements(sql_content)
    for i, stmt in enumerate(statements):
        if stmt:
            cursor.execute(stmt)
            # For migration 008, commit after UPDATE to ensure data is cleared before ALTER
            if "008_update_profile_photo_url.sql" in str(filepath) and "UPDATE" in stmt.upper() and conn:
                conn.commit()
                print(f"[INFO] Committed UPDATE statement to clear long data before ALTER")


def seed_enabled() -> bool:
    """True when RUN_SEED requests reference-data seeding on this boot."""
    return os.getenv("RUN_SEED", "").strip().lower() in ("1", "true", "yes")


def run_seeds(cursor, conn):
    """
    Apply the reference-data seeds (subjects + courses) after migrations.

    Only SEED_FILES are applied. 003_seed_demo.sql is deliberately excluded: it
    creates demo accounts with a publicly known password and is not something a
    production database should ever contain. Both files applied here end in
    ON DUPLICATE KEY UPDATE, so re-running them on every redeploy is a no-op
    rather than a duplicate-key failure.
    """
    for name in SEED_FILES:
        seed_file = SEED_DIR / name
        if not seed_file.is_file():
            print(f"[WARN] Seed file not found, skipping: {seed_file}")
            continue
        print(f"[SEED] Running {name}...")
        try:
            execute_sql_file(cursor, seed_file)
            conn.commit()
            print(f"[SUCCESS] {name} completed")
        except Exception as e:
            # Seeding is reference data, not schema: a failure here must not
            # take the whole deploy down, so log it and keep going.
            print(f"[WARN] {name} failed (continuing): {e}")
            conn.rollback()


def connect_with_retry(config, attempts: int = 6, delay: int = 5):
    """
    Connect to MySQL, retrying transient startup failures.

    On a fresh deploy the database container and the platform's private network
    are often not ready the instant this process starts, so the first connect
    can fail even though the configuration is correct. Retrying here turns that
    race into a few seconds of waiting instead of a container exit and a full
    platform-level restart cycle.
    """
    last_error = None
    for attempt in range(1, attempts + 1):
        try:
            return pymysql.connect(
                host=config["host"],
                port=config["port"],
                user=config["user"],
                password=config["password"],
                database=config["database"],
                charset="utf8mb4",
                autocommit=False,
                connect_timeout=10,
            )
        except pymysql.err.OperationalError as e:
            last_error = e
            if attempt == attempts:
                break
            print(f"[WARN] Database not reachable (attempt {attempt}/{attempts}): {e}")
            print(f"[INFO] Retrying in {delay}s...")
            time.sleep(delay)
    raise last_error


def main() -> int:
    """Run all migration files."""
    try:
        config = get_db_config()
        print(f"[INFO] Connecting to database: {config['user']}@{config['host']}:{config['port']}/{config['database']}")
        
        conn = connect_with_retry(config)


        # Get all migration files sorted by name
        migrations = sorted(MIGRATIONS_DIR.glob("*.sql"))
        
        if not migrations:
            print(f"[WARN] No migration files found in {MIGRATIONS_DIR}")
            return 0
        
        print(f"[INFO] Found {len(migrations)} migration file(s)")
        
        with conn.cursor() as cursor:
            cursor.execute("SET FOREIGN_KEY_CHECKS=0;")
            for migration_file in migrations:
                print(f"[MIGRATION] Running {migration_file.name}...")
                try:
                    # Special handling for migration 008 - verify column type before and after
                    if "008_update_profile_photo_url.sql" in str(migration_file):
                        # Check current column type
                        cursor.execute("""
                            SELECT DATA_TYPE, CHARACTER_MAXIMUM_LENGTH 
                            FROM INFORMATION_SCHEMA.COLUMNS 
                            WHERE TABLE_SCHEMA = %s 
                            AND TABLE_NAME = 'users' 
                            AND COLUMN_NAME = 'profile_photo_url'
                        """, (config['database'],))
                        before = cursor.fetchone()
                        if before:
                            data_type = before[0].lower() if before[0] else None
                            print(f"[INFO] Current column type: {before[0]}({before[1] or 'N/A'})")
                            
                            # If already TEXT type, skip the migration but verify it's correct
                            if data_type in ('text', 'longtext', 'mediumtext'):
                                print(f"[INFO] Column is already {before[0]} type - skipping migration")
                                # Still verify it's working correctly
                                conn.commit()
                            else:
                                # Column is not TEXT, need to fix it
                                print(f"[INFO] Column type is {before[0]}, needs to be changed to TEXT")
                                
                                # First, clear any data that's too long to prevent errors
                                try:
                                    cursor.execute("""
                                        UPDATE users 
                                        SET profile_photo_url = NULL 
                                        WHERE profile_photo_url IS NOT NULL 
                                        AND CHAR_LENGTH(profile_photo_url) > 500
                                    """)
                                    cleared = cursor.rowcount
                                    if cleared > 0:
                                        print(f"[INFO] Cleared {cleared} profile photo(s) that were too long")
                                    conn.commit()
                                except Exception as cleanup_e:
                                    print(f"[WARN] Could not clean up long data: {cleanup_e}")
                                    conn.rollback()
                                
                                # Run the migration
                                execute_sql_file(cursor, migration_file, conn)
                                conn.commit()
                        else:
                            # Column doesn't exist? Run migration anyway
                            print(f"[WARN] Column 'profile_photo_url' not found, running migration...")
                            execute_sql_file(cursor, migration_file, conn)
                            conn.commit()
                        
                        # Verify column type after migration
                        cursor.execute("""
                            SELECT DATA_TYPE, CHARACTER_MAXIMUM_LENGTH 
                            FROM INFORMATION_SCHEMA.COLUMNS 
                            WHERE TABLE_SCHEMA = %s 
                            AND TABLE_NAME = 'users' 
                            AND COLUMN_NAME = 'profile_photo_url'
                        """, (config['database'],))
                        after = cursor.fetchone()
                        if after:
                            after_type = after[0].lower() if after[0] else None
                            print(f"[INFO] Column type after migration: {after[0]}({after[1] or 'N/A'})")
                            if after_type not in ('text', 'longtext', 'mediumtext'):
                                print(f"[ERROR] Column type is still {after[0]}, attempting direct fix...")
                                # Try direct ALTER as fallback
                                try:
                                    conn.rollback()
                                    cursor.execute("UPDATE users SET profile_photo_url = NULL WHERE profile_photo_url IS NOT NULL AND CHAR_LENGTH(profile_photo_url) > 500")
                                    conn.commit()
                                    cursor.execute("ALTER TABLE users MODIFY COLUMN profile_photo_url TEXT NULL")
                                    conn.commit()
                                    print(f"[SUCCESS] Column type fixed directly to TEXT")
                                except Exception as direct_fix_e:
                                    print(f"[ERROR] Direct fix also failed: {direct_fix_e}")
                                    return 1
                            else:
                                print(f"[SUCCESS] Column type verified as {after[0]}")
                        else:
                            print(f"[ERROR] Could not verify column type after migration")
                            return 1
                    else:
                        # Run the migration normally for other files
                        execute_sql_file(cursor, migration_file, conn)
                    
                    print(f"[SUCCESS] {migration_file.name} completed")
                except Exception as e:
                    # Determine whether this failure simply means the migration is
                    # ALREADY APPLIED (so a redeploy can safely continue). We match
                    # by MySQL error code (robust) plus message text (fallback).
                    #
                    # DDL in MySQL implicitly commits, so a failed ALTER/CREATE here
                    # does not poison a surrounding transaction; we can keep going.
                    error_msg = str(e).lower()
                    mysql_code = e.args[0] if getattr(e, "args", None) else None
                    ALREADY_APPLIED_CODES = {
                        1050,  # table already exists
                        1060,  # duplicate column name
                        1061,  # duplicate key/index name (e.g. UNIQUE constraint)
                        1022,  # can't write; duplicate key in table
                        1826,  # duplicate foreign key constraint name
                        1091,  # can't DROP; check that the column/key exists
                        1062,  # duplicate entry for a unique key (idempotent re-insert)
                    }
                    already_applied = (
                        mysql_code in ALREADY_APPLIED_CODES
                        or "duplicate column" in error_msg
                        or "already exists" in error_msg
                        or "duplicate key name" in error_msg
                        or "duplicate foreign key" in error_msg
                        or "duplicate entry" in error_msg
                    )
                    if already_applied:
                        print(f"[SKIP] {migration_file.name} - already applied (code={mysql_code})")
                    elif "data too long" in error_msg or "1406" in str(e):
                        # Handle data too long errors - this means we need to clean data first
                        print(f"[WARN] {migration_file.name} - data too long, attempting to clean and retry...")
                        conn.rollback()
                        # Try to clean up long data
                        try:
                            cursor.execute("UPDATE users SET profile_photo_url = NULL WHERE profile_photo_url IS NOT NULL AND LENGTH(profile_photo_url) > 500;")
                            conn.commit()
                            print(f"[INFO] Cleaned up long profile_photo_url data, retrying migration...")
                            # Retry the migration
                            execute_sql_file(cursor, migration_file)
                            print(f"[SUCCESS] {migration_file.name} completed after cleanup")
                        except Exception as retry_e:
                            print(f"[ERROR] {migration_file.name} failed even after cleanup: {retry_e}")
                            conn.rollback()
                            return 1
                    else:
                        print(f"[ERROR] {migration_file.name} failed: {e}")
                        conn.rollback()
                        return 1
            cursor.execute("SET FOREIGN_KEY_CHECKS=1;")

            if seed_enabled():
                run_seeds(cursor, conn)

        conn.commit()
        conn.close()

        print("[SUCCESS] All migrations completed successfully")
        return 0
        
    except pymysql.err.OperationalError as e:
        print(f"[ERROR] Database connection failed: {e}")
        return 1
    except Exception as e:
        print(f"[ERROR] Migration failed: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())

