import anvil.files
from anvil.files import data_files
from ..MapUserModule import require_admin_or_password
import anvil.server
import anvil.tables as tables
import anvil.tables.query as q
from anvil.tables import app_tables


@anvil.server.background_task
def update_mapitem_users_task():
    # Note: If using Accelerated Tables, you can speed up the search further with:
    # rows = app_tables.mapitems_test.search(q.fetch_only("id"), id=q.less_than(108000))
    rows = app_tables.mapitems_test.search(id=q.less_than(108000))
    rows_iter = iter(rows)

    batch_size = 1000
    processed = 0
    anvil.server.task_state["processed"] = 0

    while True:
        batch_count = 0
        with tables.batch_update:
            for row in rows_iter:
                row["user"] = f"Test User #{int(row['id'])}"
                processed += 1
                batch_count += 1
                if batch_count >= batch_size:
                    break

        if batch_count == 0:
            break

        anvil.server.task_state["processed"] = processed
        if processed % 1000 == 0:
            print(f"Processed {processed:,} records...")

    print(f"Process complete! Total records updated: {processed:,}")
    return processed


@anvil.server.callable
@require_admin_or_password
def start_update_mapitem_users():
    return anvil.server.launch_background_task("update_mapitem_users_task")