"""Build the slim read-only demo DB shipped in the Fly image.

Keeps only representative runs; scrubs target connection details.
No credentials live in the DB (env-var names only), but scrub anyway.
"""
import shutil, sqlite3, sys
from pathlib import Path

KEEP_RUNS = [24, 26, 25, 5, 4]  # mega1200, core246, hard500, lightrag168, vehicle28
src = Path(sys.argv[1] if len(sys.argv) > 1 else "data/unieval.db")
dst = Path(sys.argv[2] if len(sys.argv) > 2 else "data/demo.db")
shutil.copyfile(src, dst)
db = sqlite3.connect(dst)
keep = ",".join(str(i) for i in KEEP_RUNS)
db.execute(f"DELETE FROM results WHERE run_id NOT IN ({keep})")
db.execute(f"DELETE FROM runs WHERE id NOT IN ({keep})")
db.execute("UPDATE targets SET base_url=NULL, config_json='{}'")
db.commit()
db.execute("VACUUM")
db.commit()
for run_id, status, n in db.execute(
        "SELECT run_id,status,count(*) FROM results GROUP BY run_id,status ORDER BY run_id"):
    print(run_id, status, n)
db.close()
print(dst, dst.stat().st_size // 1024, "KB")
