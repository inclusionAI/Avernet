# MySQL 052: archive listing index

On an empty MySQL 8/InnoDB schema the original non-unique archive listing
index requires 4160 bytes in utf8mb4, exceeding the 3072-byte limit. A
fresh install and an upgrade from 051 both stop before recording 052.

Use `bcs-admin migrate` with the bundled migration set. The forward-only
054 supplies the archive table with a 2240-byte secondary index; it uses
prefixes for tenant, principal, and group, not for a primary or unique key.
The columns and full-value predicates are unchanged. When 052 is selected
its prerequisite 054 is included (also for partial selection and `--emit-sql`).
The tail executes as **051 → 054 → 052 → 053**, not filename order. A manual
installer should consume the emitted plan, not concatenate a directory glob.

052 still executes its original `CREATE TABLE IF NOT EXISTS` statements and
records its original checksum. Each file has its own history entry; retry
checks each entry, not just the highest recorded number. An existing archive
table on a compatible backend is not rebuilt; an already-applied 052 keeps
its name, checksum, timestamp and data. No history update or operator-side
checksum workaround is required. SQLite is unchanged.
