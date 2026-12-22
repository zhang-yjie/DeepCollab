import sys
import time

t0 = time.time()
print("start", sys.version, flush=True)
import os
print("os ok", time.time() - t0, flush=True)
try:
    import fastapi
    print("fastapi ok", time.time() - t0, flush=True)
except Exception as e:
    print("fastapi fail", repr(e)[:200], flush=True)
print("done", time.time() - t0, flush=True)
