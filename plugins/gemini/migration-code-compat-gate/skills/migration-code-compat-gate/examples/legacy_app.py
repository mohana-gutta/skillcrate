# Example of code that a deployed release might still contain.
# If this file exists at the deployed ref, the example migration is reported as BREAKS_OLD_VERSION.
import sqlite3


def load(conn):
    return conn.execute('SELECT id, legacy_code FROM orders').fetchall()
