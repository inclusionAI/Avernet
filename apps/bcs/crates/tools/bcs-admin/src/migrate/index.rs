use super::*;

const MYSQL_UTF8MB4_MAX_INDEX_BYTES: usize = 3072;
const MYSQL_UTF8MB4_BYTES_PER_CHAR: usize = 4;

pub(super) fn validate_mysql_index_lengths(migrations: &[Migration]) -> Result<usize> {
    let mut tables = BTreeSet::new();
    let mut count = 0;
    for migration in migrations {
        for statement in split_sql_statements(&migration.sql) {
            let (header, body) = ddl_fields(&statement);
            let Some((table_name, tail)) = table_header(&header) else { continue; };
            // LIKE/AS SELECT have no inline index definitions to validate.
            let tail = tail.trim_start();
            if ["LIKE ", "AS ", "SELECT "].iter().any(|kw| keyword_prefix(tail, kw).is_some()) { continue; }
            let body = body.ok_or_else(|| anyhow!("unterminated CREATE TABLE in {}", migration.name))?;
            count += 1;
            let exists = !tables.insert(table_name.clone());
            if !(exists && table_name == "bcs_fsm_task_archives" && archive_listing::is_frozen_archive(migration)) {
                validate_mysql_table_index_lengths(migration, &table_name, &body)?;
            }
        }
    }
    Ok(count)
}

/// Split only table-level fields: quoted text, comments, prefix lengths,
/// composite indexes and type parameters do not delimit a column.
fn ddl_fields(sql: &str) -> (String, Option<Vec<String>>) {
    let mut header = None;
    let mut fields = Vec::new();
    let mut field = String::new();
    let mut depth = 0;
    let mut quote = None;
    let mut chars = sql.chars().peekable();
    while let Some(c) = chars.next() {
        if let Some(q) = quote {
            field.push(c);
            if c == q {
                if chars.next_if_eq(&q).is_some() {
                    field.push(q);
                } else {
                    quote = None;
                }
            } else if c == '\\'
                && q != '`'
                && let Some(next) = chars.next()
            {
                field.push(next);
            }
            continue;
        }
        match c {
            '\'' | '"' | '`' => {
                quote = Some(c);
                field.push(c);
            }
            '-' if chars.next_if_eq(&'-').is_some() => {
                for next in chars.by_ref() {
                    if next == '\n' {
                        break;
                    }
                }
                field.push(' ');
            }
            '#' => {
                for next in chars.by_ref() {
                    if next == '\n' {
                        break;
                    }
                }
                field.push(' ');
            }
            '/' if chars.next_if_eq(&'*').is_some() => {
                while let Some(next) = chars.next() {
                    if next == '*' && chars.next_if_eq(&'/').is_some() {
                        break;
                    }
                }
                field.push(' ');
            }
            '(' => {
                if depth == 0 {
                    header = Some(std::mem::take(&mut field));
                } else {
                    field.push(c);
                }
                depth += 1;
            }
            ')' if depth == 1 => {
                fields.push(field);
                return (header.unwrap_or_default(), Some(fields));
            }
            ')' if depth > 1 => {
                depth -= 1;
                field.push(c);
            }
            ',' if depth == 1 => fields.push(std::mem::take(&mut field)),
            c if c.is_whitespace() => {
                if !field.ends_with(' ') {
                    field.push(' ');
                }
            }
            _ => field.push(c),
        }
    }
    (header.unwrap_or(field), None)
}

pub(super) fn validate_mysql_table_index_lengths(
    migration: &Migration,
    table_name: &str,
    body: &[String],
) -> Result<()> {
    let mut column_chars = BTreeMap::new();
    for line in body {
        if let Some((name, chars)) = parse_mysql_char_column(line) {
            column_chars.insert(name, chars);
        }
    }

    for line in body {
        let Some((index_name, parts)) = parse_mysql_named_index(line) else {
            continue;
        };
        let indexed_chars = parts
            .iter()
            .map(|part| {
                part.prefix_chars
                    .or_else(|| column_chars.get(&part.column).copied())
                    .unwrap_or(0)
            })
            .sum::<usize>();
        let indexed_bytes = indexed_chars * MYSQL_UTF8MB4_BYTES_PER_CHAR;
        if indexed_bytes > MYSQL_UTF8MB4_MAX_INDEX_BYTES {
            bail!(
                "mysql migration {:03} ({}) index {}.{} is too long for utf8mb4: {} bytes > {} bytes",
                migration.number,
                migration.name,
                table_name,
                index_name,
                indexed_bytes,
                MYSQL_UTF8MB4_MAX_INDEX_BYTES
            );
        }
    }
    Ok(())
}

fn keyword_prefix<'a>(input: &'a str, prefix: &str) -> Option<&'a str> {
    let (head, rest) = input.split_at_checked(prefix.len())?;
    head.eq_ignore_ascii_case(prefix).then_some(rest)
}

fn table_header(line: &str) -> Option<(String, &str)> {
    let rest = keyword_prefix(line.trim_start(), "CREATE TABLE ")?;
    identifier(keyword_prefix(rest, "IF NOT EXISTS ").unwrap_or(rest))
}

#[cfg(test)]
pub(super) fn parse_mysql_create_table_name(line: &str) -> Option<String> {
    Some(table_header(line)?.0)
}

pub(super) fn parse_mysql_char_column(line: &str) -> Option<(String, usize)> {
    let trimmed = line.trim_start();
    let (name, rest) = identifier(trimmed)?;
    let rest = rest.trim_start().to_ascii_lowercase();
    let type_rest = rest
        .strip_prefix("varchar(")
        .or_else(|| rest.strip_prefix("char("))?;
    let length = type_rest.split(')').next()?.parse::<usize>().ok()?;
    Some((name, length))
}

pub(super) fn parse_mysql_named_index(line: &str) -> Option<(String, Vec<MysqlIndexPart>)> {
    let trimmed = line.trim_start();
    let (name, columns) = if let Some(columns) = keyword_prefix(trimmed, "PRIMARY KEY") {
        ("PRIMARY".to_owned(), columns)
    } else {
        let rest = ["UNIQUE KEY ", "UNIQUE INDEX ", "KEY ", "INDEX "].into_iter().find_map(|p| keyword_prefix(trimmed, p))?;
        identifier(rest)?
    };
    // Strip trailing index options/comments before finding the final `)`.
    let columns = columns.split(" COMMENT ").next()?.trim();
    let columns = columns.get(columns.find('(')? + 1..columns.rfind(')')?)?;
    Some((name, parse_mysql_index_parts(columns)))
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) struct MysqlIndexPart {
    pub(super) column: String,
    pub(super) prefix_chars: Option<usize>,
}

pub(super) fn parse_mysql_index_parts(input: &str) -> Vec<MysqlIndexPart> {
    input.split(',').filter_map(|part| {
        let (column, rest) = identifier(part.trim())?;
        let prefix_chars = rest.trim().strip_prefix('(')
            .and_then(|v| v.split_once(')')).and_then(|(n, _)| n.parse().ok());
        Some(MysqlIndexPart { column, prefix_chars })
    }).collect()
}

fn identifier(input: &str) -> Option<(String, &str)> {
    if let Some(rest) = input.strip_prefix('`') {
        let (name, tail) = rest.split_once('`')?;
        return Some((name.to_owned(), tail));
    }
    let end = input.find(|c: char| !c.is_ascii_alphanumeric() && c != '_').unwrap_or(input.len());
    (end != 0).then(|| (input[..end].to_owned(), &input[end..]))
}

#[cfg(test)]
mod tests {
    use super::*;
    fn migration(n: u16, sql: &str) -> Migration {
        Migration { number: n, name: if n == 52 { "fsm_task_artifacts" } else { "index-fixture" }.into(), sql: sql.into(), path: Default::default() }
    }
    #[test]
    fn single_line_statements_and_quoted_delimiters() {
        let sql = "/* header */ CREATE TABLE t (id bigint, text varchar(64) DEFAULT '),;(', KEY k (text(16))); CREATE TABLE t2 (id bigint); CREATE TABLE t3 LIKE t;";
        assert_eq!(validate_mysql_index_lengths(&[migration(1, sql)]).unwrap(), 2);
        assert!(validate_mysql_index_lengths(&[migration(1, "create table t (v varchar(900), index k(v));")]).is_err());
    }
    #[test]
    fn bundled_multiline_bare_indexes_are_not_skipped() {
        let wide = migration(52, include_str!("../../../../../migrations/mysql/052_fsm_task_artifacts.sql"));
        let prerequisite = migration(54, include_str!("../../../../../migrations/mysql/054_fsm_archive_listing_bootstrap.sql"));
        assert!(validate_mysql_index_lengths(std::slice::from_ref(&wide)).unwrap_err().to_string().contains("idx_fsm_task_archives_listing"));
        assert_eq!(validate_mysql_index_lengths(&[prerequisite, wide]).unwrap(), 3);
    }
}
