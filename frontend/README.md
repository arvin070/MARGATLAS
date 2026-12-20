# frontend/ — M15 road safety GIS dashboard

React 19 + TypeScript + MapLibre GL JS, built with Vite. It talks only to the MARGATLAS API (M14/M15) and shows no
data of its own. See [docs/DASHBOARD.md](../docs/DASHBOARD.md) for sections, labelling rules, how to run it and
what was tested.

```bash
npm ci
npm run dev              # http://127.0.0.1:5173/app/ (proxies /api to MARGATLAS_API, default 127.0.0.1:8765)
npm test                 # unit tests
npm run build            # dist/ (serve with MARGATLAS_FRONTEND_DIST)
MARGATLAS_STACK=/tmp/mstack/stack.json npm run test:integration   # against scripts/dashboard_stack.py
```

Needs Node 20.18 or later.
