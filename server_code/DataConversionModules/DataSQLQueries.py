import anvil.files
from anvil.files import data_files
from ..MapUserModule import require_admin_or_password
import anvil.secrets
import ast
import json
import re
from collections import Counter
import anvil.server
import anvil.tables as tables
from anvil.tables import app_tables, query as q


@anvil.server.callable
@require_admin_or_password
def execute_raw_sql_query(table_name, sql_query):
    """
    General-purpose query processor.
    Supports:
      - 'schema' / 'columns' / 'desc'
      - 'count by <column_name>' (or simple GROUP BY SQL without WHERE/JOIN)
      - JSON filter dicts: {"country_code": "GB"}
      - Comma/newline-separated list of IDs or Users
      - Simple natural-language count / lookup commands
    """
    if not table_name or not table_name.strip():
        return "Error: Please enter a Data Table name."

    clean_table_name = table_name.strip().lower()
    target_table = getattr(app_tables, clean_table_name, None)

    if target_table is None:
        available_tables = [t for t in dir(app_tables) if not t.startswith('_')]
        return f"Error: Data Table '{table_name.strip()}' not found.\nAvailable tables: {', '.join(available_tables)}"

    raw_input = (sql_query or "").strip()

    try:
        rows = []
        col_info = {c.get('name'): c.get('type') for c in target_table.list_columns()}
        col_names = list(col_info.keys())

        # Helper to count records grouped by a column
        def count_by_column(col_name):
            matched_col = next((c for c in col_names if c.lower() == col_name.lower()), None)
            if not matched_col:
                return f"Error: Column '{col_name}' not found. Available columns: {', '.join(col_names)}"

            fetched = target_table.search(q.fetch_only(matched_col))
            counts = Counter(r[matched_col] for r in fetched)
            total = sum(counts.values())

            lines = [
                f"Table: {clean_table_name} ({total} total rows, {len(counts)} distinct '{matched_col}' values)",
                f"{matched_col} | count",
                "-" * 40,
            ]
            for val, cnt in counts.most_common():
                display_val = "NULL" if val is None else str(val)
                lines.append(f"{display_val} | {cnt}")
            return "\n".join(lines)

        # 1. Schema / Column lookup command
        if raw_input.lower() in ['', 'schema', 'columns', 'desc', 'describe']:
            schema_output = [f"Schema for table '{clean_table_name}':", "-" * 40]
            for col_name, col_type in col_info.items():
                schema_output.append(f"• {col_name} ({col_type})")
            return "\n".join(schema_output)

        # 2. "count by <column>" command
        count_by_match = re.match(r"^count\s+by\s+([a-zA-Z_][a-zA-Z0-9_]*)$", raw_input, re.IGNORECASE)
        if count_by_match:
            return count_by_column(count_by_match.group(1))

        # 3. Guard against raw SQL statements falling into the ID-list branch
        if re.match(r"^(select|with|insert|update|delete)\b", raw_input, re.IGNORECASE):
            # Support simple GROUP BY count queries without WHERE/JOIN/HAVING
            group_match = re.search(r"\bgroup\s+by\s+([a-zA-Z_][a-zA-Z0-9_]*)\b", raw_input, re.IGNORECASE)
            has_count = re.search(r"\bcount\s*\(", raw_input, re.IGNORECASE)
            has_unsupported = re.search(r"\b(where|join|having|union)\b", raw_input, re.IGNORECASE)

            if group_match and has_count and not has_unsupported:
                return count_by_column(group_match.group(1))

            return (
                "Error: This query box does not run a full SQL engine.\n"
                "Try one of these instead:\n"
                "• count by country_code\n"
                "• schema\n"
                "• {\"country_code\": \"GB\"}"
            )

        # 4. JSON / Dictionary filter
        elif raw_input.startswith("{") and raw_input.endswith("}"):
            try:
                filters = json.loads(raw_input)
            except json.JSONDecodeError:
                filters = ast.literal_eval(raw_input)
            rows = list(target_table.search(**filters))

        # 5. Comma/Newline separated list of IDs or Users
        elif "," in raw_input or "\n" in raw_input or " " not in raw_input:
            cleaned = raw_input.replace("'", "").replace('"', "")
            search_terms = [item.strip() for item in cleaned.replace("\n", ",").split(",") if item.strip()]

            if 'user' in col_names:
                rows = list(target_table.search(user=q.any_of(*search_terms)))
            elif 'id' in col_names:
                if col_info.get('id') == 'number':
                    numeric_ids = []
                    for term in search_terms:
                        try:
                            numeric_ids.append(int(term))
                        except ValueError:
                            try:
                                numeric_ids.append(float(term))
                            except ValueError:
                                return f"Error: Column 'id' expects numbers, not '{term}'."
                    rows = list(target_table.search(id=q.any_of(*numeric_ids)))
                else:
                    rows = list(target_table.search(id=q.any_of(*search_terms)))
            else:
                rows = list(target_table.search())

        # 6. Natural Language / Plain Text instructions
        else:
            text_lower = raw_input.lower()

            if any(phrase in text_lower for phrase in ["how many", "count", "total", "number of"]):
                total_count = len(target_table.search())
                return f"Table: {clean_table_name}\nTotal records: {total_count}"

            elif "nsw" in text_lower:
                if 'city' in col_names:
                    rows = list(target_table.search(city="NSW"))
                elif 'user' in col_names:
                    rows = [r for r in target_table.search() if r['user'] and 'NSW' in r['user']]
            else:
                rows = list(target_table.search())

        if not rows:
            return f"Table: {clean_table_name}\n0 matching rows found."

        # Format rows into a clean text output
        columns = list(dict(rows[0]).keys())
        header = " | ".join(columns)
        separator = "-" * min(len(header), 120)

        formatted_rows = []
        for r in rows[:100]:
            row_dict = dict(r)
            formatted_rows.append(" | ".join([str(row_dict.get(col, "")) for col in columns]))

        output = [
            f"Table: {clean_table_name} ({len(rows)} rows returned)",
            f"Columns: {header}",
            separator
        ] + formatted_rows

        if len(rows) > 100:
            output.append("\n[Notice: Output truncated to first 100 rows]")

        return "\n".join(output)

    except Exception as e:
        return f"Execution Error: {str(e)}"