# PS5 stock watch

GitHub Actions checks US stock for the PS5 Slim Disc and PS5 Pro every 5 minutes and posts to a webhook when a listing is confirmed in stock after being out of stock.

Sources:

- PlayStation Direct product API: new and certified refurbished Slim Disc and Pro
- Best Buy price API: Pro only (SKU 6601524)
- Target product page: Slim Disc and Pro ship-to-home availability

Retailers that time out or return a bot wall are logged in one line. The job still succeeds, and nothing is posted when nothing new is in stock. The same listing stays quiet while it remains in stock. Alert state is an Actions cache entry, so a later sell-out and restock posts again. The first run has no saved state, so a listing that is already in stock posts once.

The webhook bearer token is the `PS5_WEBHOOK_KEY` repository secret. The checker never prints it.

## Run locally

Python 3 standard library only. No install.

```bash
python3 ps5_stock.py --dry-run
```

That prints one status line per product and does not post or update alert state.

## Run in Actions

Actions → PS5 stock watch → Run workflow. Leave dry run off to post, or turn it on to print status only. The schedule is `*/5 * * * *` in `.github/workflows/ps5-stock.yml`.
