# ADR-0003: Hypermedia-Driven Architecture (FastAPI + Jinja2 + HTMX) over Single-Page Applications (SPA)

## Status
Accepted (2026-11-01)

## Context
Modern SaaS enterprise applications frequently default to decoupled Single-Page Application (SPA) architectures (React, Vue, Angular) backed by JSON REST or GraphQL APIs. However, for NexusCRM, this approach introduced significant operational overhead:
1. **State Duplication & Drift:** Maintaining synchronization between frontend client stores (Redux, Pinia) and backend relational models created redundant validation logic and serialization boilerplate.
2. **Heavy Client Bundle Overhead:** Large JavaScript bundles increase initial load times, especially for field sales agents operating on mobile devices or unstable 4G/5G connections.
3. **Complex Build Tooling:** Managing Node.js toolchains, Vite/Webpack bundling, npm dependency vulnerabilities, and hydration mismatches detracts from core business domain velocity.

## Decision
We adopted a **Hypermedia-Driven Architecture** utilizing:
1. **Server-Side Templating with Jinja2:** High-performance, memory-efficient template rendering directly within the FastAPI async event loop.
2. **HTMX for Dynamic Interactivity:** Leveraging declarative HTML attributes (`hx-get`, `hx-post`, `hx-swap`, `hx-target`, `hx-trigger`, and `hx-disabled-elt`) to request HTML fragments (partials) and swap DOM elements without full-page reloads.
3. **Out-of-Band Swaps (hx-swap-oob):** Updating peripheral components (KPI counters, morning worklists, notification toasts, navigation badges) in a single HTTP response.
4. **DaisyUI Semantic Tokens & Tailwind CSS:** Semantic CSS classes providing unified design tokens, dark/light themes, and strict RTL bidi support without utility class sprawl.
5. **Strict Zero-Inline-JS Rule:** Enforcing that all client-side logic resides exclusively in external files under `src/nexuscrm/static/js/`, preventing memory leaks and adhering strictly to Content Security Policy (CSP).

## Consequences
### Positive
- **Drastic Latency Reduction:** Initial page render is instantaneous (<200ms) with lightweight payloads.
- **Single Source of Truth:** Business domain rules, authorization checks, and formatting reside exclusively on the server.
- **Simplified Deployment:** Single Python container serves both application hypermedia and API endpoints, eliminating cross-origin (CORS) complexity and multi-stage frontend build pipelines.

### Negative / Trade-offs
- Requires disciplined modular organization of Jinja2 partials (`templates/*/partials/`).
- Complex visual canvas interactions (e.g., Drawflow DAG editor) still require dedicated JavaScript modules, integrated via custom event dispatches.
