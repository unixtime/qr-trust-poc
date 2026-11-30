# Native verifier PostgreSQL tests

These three opt-in tests exercise the real projection queries, signed scanner
decision path, verdict cache, SQL timeout degradation and terminal-revocation
trigger. Ordinary collection skips them before accessing native-test credentials
or connecting. An invalid opt-in or missing configuration fails, rather than skips.

They run only against the separately provisioned local PostgreSQL 18 database
`qr_verifier_test_20260909` on `127.0.0.1:5432`, using the existing `qr_admin`
credential and lowering the effective role to
`qr_verifier_test_owner_20260909`. This is functional validation, not proof of
restricted-LOGIN isolation. No SQLite substitute is provided.

## Prerequisites

- Explicit authorization to use this dedicated test database. Pins are not permission.
- Existing reviewed provisioning and Alembic migrations at the current repository
  head. Tests refuse a stale/missing migration head and do not migrate or repair it.
- An isolated backend environment synced with `uv sync --locked`; use its Python.
- Database OID, owner OID and cluster identifier obtained from the provisioning
  receipt, independently of the connection being checked.
- Existing admin password injected through `QRTRUST_NATIVE_PG_PASSWORD`, never a
  command argument, committed file, test report or shell history. Native database
  access does not discover Docker secrets or use application connection defaults.

Provide these environment variables through the approved local secret/run wrapper:

```text
QRTRUST_NATIVE_PG=1
QRTRUST_NATIVE_PG_DATABASE_OID=<receipt database OID>
QRTRUST_NATIVE_PG_OWNER_OID=<receipt owner OID>
QRTRUST_NATIVE_PG_CLUSTER_ID=<receipt cluster identifier>
QRTRUST_NATIVE_PG_PASSWORD=<injected existing credential>
```

Use a clean source snapshot without `.env` files, as application settings can
otherwise load unrelated local configuration. From that snapshot's repository
root, with `PYTHONPATH=.` and automatic plugin loading disabled:

```sh
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 "$TEST_PYTHON" -B -m pytest \
  -c backend/pyproject.toml -p pytest_asyncio.plugin -p no:cacheprovider \
  --tb=short -q backend/tests/test_projection_native_pg.py
```

Do not use `--showlocals` or dump the environment: live credentials are in process
memory. The examples contain placeholders, not usable credentials. Do not invoke
the old `live_verifier_server_with_db` fixture, which targets the development DB.

## Effects and cleanup

Each test acquires a cooperating-suite advisory lock, validates the catalog and
effective role on every connection, and creates one random synthetic hierarchy
in the dedicated database. Setup and cleanup are separate atomic transactions;
production reads use separate real connections and therefore see committed rows.
Cleanup is registered immediately after setup and runs even if later fixture setup
or the test fails. It deletes only that exact new root/issuer/certificate hierarchy,
requires one deleted row per table, and bumps the governance version. It never
uses TRUNCATE, wildcard deletion, schema drops or deletion of prior test records.
Version increments are deliberately not rewound.

The timeout test briefly locks only this database's governance-version table. It
uses a real query timeout and controlled last-success time for the 35-second case;
it does not sleep 35 seconds or stop PostgreSQL. Tests use in-process ASGI HTTP,
not a listener, browser or mobile OS. No external URL is fetched.

Cancellation/process death or a lost connection at commit can leave a synthetic
hierarchy. Treat that as failed qualification requiring inspection; do not broaden
cleanup to pre-existing records. A cleanup cardinality mismatch also fails closed
and rolls back. The advisory lock coordinates only this suite, not arbitrary users.

Offline guard tests are in `test_native_pg_safety.py`; run them without native
authorization. They use fake transports, not a second database implementation.
