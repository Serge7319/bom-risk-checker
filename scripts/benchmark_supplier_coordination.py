"""Measure coordination with simulated supplier responses. No external HTTP."""
import argparse
import json
import statistics
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from integrations.supplier_request_manager import cached_supplier_lookup, supplier_http_request


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--parts", type=int, default=100)
    args = parser.parse_args()
    run_id = uuid.uuid4().hex
    providers = ("DigiKey", "Mouser", "Newark")
    calls = []
    def lookup(pair):
        provider, index = pair
        start = time.perf_counter()
        def operation():
            def simulated_http():
                calls.append((provider, index))
                return SimpleNamespace(status_code=200, headers={})
            supplier_http_request(provider, simulated_http)
            return {"stock": 1000, "mpn": f"{run_id}-{index}"}
        cached_supplier_lookup(provider, f"{run_id}-{index}", "", operation,
                               lambda result: result.get("stock") is not None)
        return time.perf_counter() - start
    start = time.perf_counter()
    checkpoints = {}
    for end in sorted(set([n for n in (36, 50, 100) if n <= args.parts] + [args.parts])):
        begin = max(checkpoints, default=0)
        with ThreadPoolExecutor(max_workers=12) as pool:
            list(pool.map(lookup, ((p, i) for i in range(begin, end) for p in providers)))
        checkpoints[end] = round(time.perf_counter() - start, 3)
    cold_calls = len(calls)
    warm_start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=12) as pool:
        list(pool.map(lookup, ((p, i) for i in range(args.parts) for p in providers)))
    print(json.dumps({"mode": "simulated HTTP", "cold_seconds_at_parts": checkpoints,
                      "cold_provider_calls": cold_calls, "warm_provider_calls": len(calls) - cold_calls,
                      "warm_seconds": round(time.perf_counter() - warm_start, 3)}, indent=2))


if __name__ == "__main__":
    main()
