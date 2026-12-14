# CommerceFlow dashboard

The operations dashboard for CommerceFlow AI (Next.js, App Router). It reads everything through the CommerceFlow
API and stores nothing itself.

| Page | What it shows |
|---|---|
| `/` | the review queue and how often operators agreed with the AI suggestion |
| `/reviews/[id]` | rule flags, the AI suggestion, the order, and the approve / reject form (a reason is required) |
| `/orders` | where the rules routed each order; no customer data |
| `/tickets` | triage and the draft reply; nothing is ever sent from here |
| `/executions` | jobs, attempts and LLM calls with their cost |
| `/evals` | the newest eval report per suite and mode |
| `/audit` | every decision, from the append-only audit log |

## Security

- Every page needs a sign-in (HTTP Basic, `proxy.ts`), and a decision checks it again in the server action.
  The signed-in name is what the audit log records.
- The API key (`DASHBOARD_API_KEY`) is used only in server code (`lib/api.ts` imports `server-only`), so it never
  reaches the browser.
- One operator account, meant for localhost. An internet deployment needs HTTPS and a real identity provider.

## Run

The root `make demo` builds and starts it in Docker on http://localhost:3000. For development, create
`.env.local` here:

```bash
API_BASE_URL=http://localhost:8000
DASHBOARD_API_KEY=            # the same value as in the root .env
DASHBOARD_OPERATOR_USER=operator
DASHBOARD_OPERATOR_PASSWORD=
```

then `npm install && npm run dev`. Checks: `npm run lint` and `npm run build` (the build also type-checks).
