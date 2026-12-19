# History Chatbot: web frontend

React 19 + Vite 7 + Tailwind 4 single-page app for the History tutor. The React Compiler is enabled (`babel-plugin-react-compiler`), which slows Vite dev and build slightly.

For setup, environment variables, Docker and troubleshooting, see the [root README](../../README.md).

## Quick start

```powershell
npm install
npm run dev       # http://localhost:3001
```

Create `.env.development.local` (git-ignored) so the app talks to your local services instead of the remote URLs in `.env.development`:

```
VITE_API_URL=http://localhost:8000
VITE_COPILOT_RUNTIME_URL=http://localhost:8200/api/copilotkit
```

Leave `VITE_COPILOT_RUNTIME_URL` empty to use the legacy `/chat` (NDJSON) transport instead of CopilotKit.

## Scripts

| Command | What it does |
|---|---|
| `npm run dev` | Start the Vite dev server |
| `npm run build` | Production build |
| `npm run preview` | Preview the production build |
| `npm test` | Run the unit tests (vitest) |
| `npm run lint` | Run ESLint |

## Layout

| Path | Contents |
|---|---|
| `src/pages/` | Home, Chatbot, Login, Register, NotFound |
| `src/layouts/` | `TheLayout`: picks the chat transport (CopilotKit or legacy `/chat`) |
| `src/components/` | Chat UI, sidebar, quiz modal, agent activity, etc. |
| `src/copilot/` | CopilotKit provider, config and transport |
| `src/utils/` | Auth, chat history, NDJSON / AG-UI stream parsing, markdown helpers (with tests) |
