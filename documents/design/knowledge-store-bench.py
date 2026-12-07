"""Knowledge store step 2.0: how each candidate searches N chunks of DIM dims.

Data: clustered unit vectors (like real embeddings), random text from a word list.
How it was run (documents/design/knowledge-store.md, "Measured"):

    docker network create kbench
    docker run -d --name kb-pg --network kbench -e POSTGRES_PASSWORD=pw pgvector/pgvector:pg18
    docker run -d --name kb-mysql --network kbench -e MYSQL_ROOT_PASSWORD=pw \
        -e MYSQL_DATABASE=bench mysql:8.4 --innodb-ft-min-token-size=2
    docker run --rm --network kbench -v "$PWD/documents/design:/bench:ro" python:3.11-slim \
        sh -c "pip install -q numpy sqlite-vec==0.1.9 psycopg2-binary pymysql && python -I /bench/knowledge-store-bench.py"

Arguments, all optional: dim=768 sizes=10000,100000 only=<names printed, comma-separated>.
"""
import array, json, math, random, sqlite3, statistics, struct, sys, time

ARGS = dict(a.split("=", 1) for a in sys.argv[1:])
DIM = int(ARGS.get("dim", 768))
SIZES = [int(x) for x in ARGS.get("sizes", "10000,100000").split(",")]
Q, K = 20, 10
rng = random.Random(7)
WORDS = [f"w{i}" for i in range(5000)]

def unit(v):
    n = math.sqrt(sum(x * x for x in v)); return [x / n for x in v]

def make(n):
    cents = [[rng.gauss(0, 1) for _ in range(DIM)] for _ in range(200)]
    vecs, texts = [], []
    for i in range(n):
        c = cents[i % 200]
        vecs.append(unit([x + rng.gauss(0, 0.6) for x in c]))
        texts.append(" ".join(rng.choice(WORDS) for _ in range(120)))
    qs = [unit([x + rng.gauss(0, 0.6) for x in cents[rng.randrange(200)]]) for _ in range(Q)]
    return vecs, texts, qs

def ms(samples): return f"p50 {statistics.median(samples)*1000:.1f} ms, max {max(samples)*1000:.1f} ms"

def exact(vecs, q):
    import numpy as np
    m = np.asarray(vecs, dtype=np.float32); s = m @ np.asarray(q, dtype=np.float32)
    return set(np.argsort(-s)[:K].tolist())

def py_scan(vecs, qs, n):
    if n > 10000: return "skipped (too slow)"
    blobs = [json.dumps(v) for v in vecs]
    t = []
    for q in qs[:3]:
        t0 = time.perf_counter()
        best = sorted(((sum(a*b for a, b in zip(json.loads(bl), q)), i) for i, bl in enumerate(blobs)), reverse=True)[:K]
        t.append(time.perf_counter() - t0)
    return "JSON + pure Python: " + ms(t)

def np_scan(vecs, qs):
    import numpy as np
    blobs = [array.array("f", v).tobytes() for v in vecs]
    t = []
    for q in qs:
        t0 = time.perf_counter()
        m = np.frombuffer(b"".join(blobs), dtype=np.float32).reshape(len(blobs), DIM)
        s = m @ np.asarray(q, dtype=np.float32); np.argpartition(-s, K)[:K]
        t.append(time.perf_counter() - t0)
    return "float32 blobs + numpy (incl. join): " + ms(t)

def sqlite_vec(vecs, texts, qs, n):
    import sqlite_vec
    db = sqlite3.connect(":memory:"); db.enable_load_extension(True); sqlite_vec.load(db)
    db.execute(f"create virtual table v using vec0(embedding float[{DIM}] distance_metric=cosine)")
    t0 = time.perf_counter()
    db.executemany("insert into v(rowid, embedding) values (?, ?)", ((i, array.array('f', v).tobytes()) for i, v in enumerate(vecs)))
    load = time.perf_counter() - t0
    t, rec = [], []
    for q in qs:
        t0 = time.perf_counter()
        rows = db.execute("select rowid from v where embedding match ? and k = ?", (array.array('f', q).tobytes(), K)).fetchall()
        t.append(time.perf_counter() - t0)
        rec.append(len({r[0] for r in rows} & exact(vecs, q)) / K)
    db.execute("create virtual table f using fts5(body)")
    db.executemany("insert into f(rowid, body) values (?, ?)", enumerate(texts))
    ft = []
    for _ in range(Q):
        w = rng.choice(WORDS); t0 = time.perf_counter()
        db.execute("select rowid from f where f match ? order by rank limit 10", (w,)).fetchall()
        ft.append(time.perf_counter() - t0)
    return f"vec0 KNN: {ms(t)}, recall {statistics.mean(rec):.2f}, insert {load:.1f} s; FTS5: {ms(ft)}"

def pg(vecs, texts, qs, n):
    import psycopg2
    c = psycopg2.connect(host="kb-pg", user="postgres", password="pw", dbname="postgres"); c.autocommit = True
    cur = c.cursor()
    cur.execute("create extension if not exists vector")
    cur.execute("drop table if exists chunks")
    cur.execute(f"create table chunks (id int primary key, project int, body text, embedding vector({DIM}))")
    from psycopg2.extras import execute_values
    t0 = time.perf_counter()
    execute_values(cur, "insert into chunks values %s",
                   [(i, 1, texts[i], "[" + ",".join(f"{x:.6f}" for x in v) + "]") for i, v in enumerate(vecs)], page_size=1000)
    load = time.perf_counter() - t0
    qv = ["[" + ",".join(f"{x:.6f}" for x in q) + "]" for q in qs]
    def run():
        t, rec = [], []
        for q, s in zip(qs, qv):
            t0 = time.perf_counter()
            cur.execute("select id from chunks where project = 1 order by embedding <=> %s::vector limit %s", (s, K))
            ids = {r[0] for r in cur.fetchall()}
            t.append(time.perf_counter() - t0); rec.append(len(ids & exact(vecs, q)) / K)
        return t, rec
    t_scan, r_scan = run()
    t0 = time.perf_counter()
    cur.execute("set maintenance_work_mem = '1GB'")
    cur.execute("create index on chunks using hnsw (embedding vector_cosine_ops)")
    build = time.perf_counter() - t0
    t_h, r_h = run()
    cur.execute("alter table chunks add column tsv tsvector generated always as (to_tsvector('simple', body)) stored")
    cur.execute("create index on chunks using gin (tsv)")
    ft = []
    for _ in range(Q):
        w = rng.choice(WORDS); t0 = time.perf_counter()
        cur.execute("select id from chunks where tsv @@ plainto_tsquery('simple', %s) order by ts_rank(tsv, plainto_tsquery('simple', %s)) desc limit 10", (w, w)); cur.fetchall()
        ft.append(time.perf_counter() - t0)
    return (f"exact scan: {ms(t_scan)}; HNSW build {build:.1f} s, query {ms(t_h)}, recall {statistics.mean(r_h):.2f}; "
            f"insert {load:.1f} s; full text: {ms(ft)}")

def mysql(vecs, texts, qs, n):
    import pymysql, numpy as np
    c = pymysql.connect(host="kb-mysql", user="root", password="pw", database="bench", autocommit=True); cur = c.cursor()
    cur.execute("drop table if exists chunks")
    cur.execute("create table chunks (id int primary key, project int, body mediumtext, embedding mediumblob, key(project), fulltext(body))")
    t0 = time.perf_counter()
    rows = [(i, 1, texts[i], array.array('f', v).tobytes()) for i, v in enumerate(vecs)]
    for s in range(0, n, 1000):
        cur.executemany("insert into chunks values (%s,%s,%s,%s)", rows[s:s+1000])
    load = time.perf_counter() - t0
    t = []
    for q in qs[:5]:
        t0 = time.perf_counter()
        cur.execute("select id, embedding from chunks where project = 1"); got = cur.fetchall()
        m = np.frombuffer(b"".join(r[1] for r in got), dtype=np.float32).reshape(len(got), DIM)
        s = m @ np.asarray(q, dtype=np.float32); np.argpartition(-s, K)[:K]
        t.append(time.perf_counter() - t0)
    ft = []
    for _ in range(Q):
        w = rng.choice(WORDS); t0 = time.perf_counter()
        cur.execute("select id from chunks where match(body) against (%s) limit 10", (w,)); cur.fetchall()
        ft.append(time.perf_counter() - t0)
    return f"fetch all + numpy: {ms(t)}; insert {load:.1f} s; FULLTEXT: {ms(ft)}"

for n in SIZES:
    vecs, texts, qs = make(n)
    print(f"\n== {n} chunks x {DIM} dims ==", flush=True)
    ONLY = ARGS.get("only")
    for name, fn in (("python", lambda: py_scan(vecs, qs, n)), ("numpy", lambda: np_scan(vecs, qs)),
                     ("sqlite-vec", lambda: sqlite_vec(vecs, texts, qs, n)), ("postgresql", lambda: pg(vecs, texts, qs, n)),
                     ("mysql 8.4", lambda: mysql(vecs, texts, qs, n))):
        if ONLY and name not in ONLY.split(","): continue
        try:
            print(f"{name}: {fn()}", flush=True)
        except Exception as e:
            print(f"{name}: ERROR {e!r}", flush=True)
