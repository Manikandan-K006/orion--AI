import os
import re
import mysql.connector
from dotenv import load_dotenv

load_dotenv('backend/.env')

db_host = os.environ.get("DB_HOST", "127.0.0.1")
db_port = int(os.environ.get("DB_PORT", 3306))
db_user = os.environ.get("DB_USER", "root")
db_password = os.environ.get("DB_PASSWORD", "")
db_name = os.environ.get("DB_NAME", "speaksense_ai")

print(f"Connecting to MySQL on {db_host}:{db_port} as {db_user}...")
conn = mysql.connector.connect(
    host=db_host,
    port=db_port,
    user=db_user,
    password=db_password,
    autocommit=True
)
cursor = conn.cursor()

print("Creating database if not exists...")
cursor.execute(f"CREATE DATABASE IF NOT EXISTS `{db_name}` DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;")
cursor.execute(f"USE `{db_name}`;")

# Read and execute schema.sql
schema_path = "database/schema.sql"
print(f"Reading {schema_path}...")
with open(schema_path, "r", encoding="utf-8") as f:
    sql_script = f.read()

# Remove comment lines
cleaned_statements = []
current_stmt = []
for line in sql_script.splitlines():
    stripped = line.strip()
    if stripped.startswith("--") or stripped.startswith("/*") or not stripped:
        continue
    current_stmt.append(line)
    if stripped.endswith(";"):
        stmt = "\n".join(current_stmt).strip()
        cleaned_statements.append(stmt)
        current_stmt = []

print(f"Executing {len(cleaned_statements)} statements from schema.sql...")
executed = 0
for stmt in cleaned_statements:
    try:
        cursor.execute(stmt)
        executed += 1
    except Exception as e:
        # Ignore already exists errors
        err_msg = str(e)
        if "already exists" in err_msg.lower():
            continue
        print(f"Notice on statement: {err_msg[:120]}")

print(f"Executed {executed} statements successfully.")
cursor.close()
conn.close()
