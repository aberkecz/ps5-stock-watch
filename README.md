# PS5 stock watch

A GitHub Actions job watches US stock for the PS5 Slim Disc and PS5 Pro. It checks every 3 minutes for about 5 hours 45 minutes, then dispatches itself on `main` so the next run continues the watch. The job timeout is 355 minutes, under the 6 hour runner limit, so the loop can finish and chain instead of being killed.

The schedule `17 * * * *` is a watchdog. It starts a run when the chain has stopped. `workflow_dispatch` starts one by hand. Concurrency group `ps5-stock-watch` allows a single watcher; an extra trigger waits, and a newer waiting run replaces the older one. A failed loop still dispatches the next run. A cancelled run does not.

Sources:

- PlayStation Direct product API: new and certified refurbished Slim Disc and Pro
- Best Buy price API: Pro only (SKU 6601524), national button state
- Best Buy Austin-area stores, pickup or in-store, new units sold by Best Buy at most $5 over list: Pro SKU `6601524` ($899.99) and Slim Disc SKU `12700852` ($649.99, model 1000049888). Stores are Mueller Airport `1153`, North Austin `203`, Southpark Meadows `2516`, South Austin `204` (the Highway 290 store for Sunset Valley, which has no Best Buy of its own), Round Rock `859`, and Cedar Park `178`. Open-box stock is ignored. Each store and SKU has its own alert state, and the store name is in the alert label. A blocked or unread store is unknown and does not alert.
- Target product page: Slim Disc and Pro ship-to-home availability
- Target store 1542 (Airport Blvd, 5621 N IH 35, Austin TX 78723): Slim Disc and Pro in-store and order pickup. A backup store in that response is ignored. This source has its own alert state (`target_store_1542`), and a positive read is confirmed with the same 2 second recheck before an alert.
- Walmart.com: new PS5 Pro, item `18235967161`, and new PS5 Slim Disc, item `17816601985`. A hit requires Walmart.com as the seller, a price at most $5 over list ($899.99 Pro, $649.99 Slim), and shipping or pickup that can be purchased. Marketplace sellers do not count. A bot wall is unknown and does not alert.
- Micro Center Austin (store id 215, 12707 N. Mopac Expy): new PS5 Pro SKUs `995068` and `775361`, and new PS5 Slim Disc SKU `995076`. In-store only. A hit requires the Austin page to show a new-unit count above zero at most $5 over list. Open-box units are ignored. Each SKU has its own alert state. A blocked or unreadable page is unknown and does not alert.

Each request times out after 5 seconds. A listing that looks in stock is checked again after 2 seconds, and the webhook is posted only when that second check is still in stock. A source that fails is one log line. The loop keeps going.

Alert state stays in memory for the run, so a listing that remains in stock alerts once. A sell-out followed by another in-stock check alerts again. When the run ends, that state is saved with `actions/cache` as `ps5-state-<run id>`. The next run restores the newest `ps5-state-` entry, and still accepts a `ps5-stock-state-` entry saved by the previous one-shot job. The first run with no saved state posts once for a listing that is already in stock.

Each pass logs one line: the time and the status of each listing. The webhook bearer token is the `PS5_WEBHOOK_KEY` repository secret. The checker never prints it.

## Run locally

Python 3 standard library only. No install.

```bash
python3 ps5_stock.py --once --dry-run
```

That prints one status line per product and does not post or update alert state. `--dry-run` alone is the same single pass.

```bash
python3 -m unittest test_ps5_stock.py
```

That checks the Walmart, Micro Center, and Best Buy store parsers without calling the network.

```bash
python3 ps5_stock.py --loop
```

That runs the same 3 minute loop for about 5 hours 45 minutes. `--dry-run` with `--loop` skips the webhook and does not write alert state.

## Run in Actions

Actions → PS5 stock watch → Run workflow. Leave dry run off to watch and post. Turn dry run on for a single status pass that does not post, does not save state, and does not start the next run. The workflow file is `.github/workflows/ps5-stock.yml`.
