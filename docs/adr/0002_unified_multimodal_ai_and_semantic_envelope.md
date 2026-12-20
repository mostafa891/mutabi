# ADR-0002: Unified Multimodal AI Architecture, Direct Audio Extraction & Semantic Document Envelope RAG

## Status
Accepted (2026-10-25)

## Context
NexusCRM requires deep AI automation across 4 strategic pillars:
1. **Intelligent Lead & Call Extraction** (from chat transcripts and recorded voice calls).
2. **Contextual Sales & Support Copilot** (RAG grounded in customer history and historically won deals).
3. **Visual Workflow Generation** (Text-to-Drawflow visual DAGs).
4. **Smart Template Ghostwriter** (Dynamic Jinja2 email/WhatsApp templates).

In traditional AI architectures (2022-2023), processing audio required a **cascaded pipeline**:
- Step 1: Speech-to-Text (STT) model like OpenAI Whisper converting audio to flat text.
- Step 2: Large Language Model (LLM) analyzing the flat text to extract CRM entities.

Additionally, standard naive RAG systems embed raw conversation text into vector stores without relational business outcomes, resulting in severe "semantic blindness" where unsuccessful or failed deal conversations are retrieved alongside winning ones.

## Decision

We officially adopt a **Unified Multimodal Architecture** and **Semantic Envelope Strategy**:

### 1. Rejection of Cascaded Whisper Pipeline in Favor of Native Multimodal LLMs
We reject running a separate STT transcription service (Whisper). Instead, audio files (voice notes, call recordings) and text conversations are fed directly into a **Single-Shot Native Multimodal LLM** (e.g., `gemini-1.5/2.0-flash`, `gpt-4o-audio`, or locally `qwen2-audio` via `litellm`):
- **Acoustic Nuance & Prosody Preservation:** The multimodal model directly perceives vocal cadence, hesitation, tone (hesitant, confident, frustrated), and conversational pauses, yielding higher-fidelity sentiment and objection classification than flat text transcription.
- **Latency Reduction:** Eliminates sequential HTTP roundtrips, reducing extraction latency by ~60%.
- **Zero Cascading Error:** Prevents phonetic transcription mistakes from corrupting CRM entity extraction.
- **Unified Interface:** The same endpoint and Pydantic schema handle both audio uploads and text pastes seamlessly.

### 2. Semantic Document Envelope for Vector Embeddings
Before generating 384-dimensional vectors with the local `IBM Granite 107M Multilingual` (or fallback) model, records are formatted using `SemanticDocumentBuilder`:
- Incorporates business context: `[Record Type]`, `[Customer Stage]`, `[Deal Value]`, `[Outcome Status: WON/LOST]`, and `[Resolution Steps]`.
- Implements **Event-Driven Outcome Re-indexing** via ARQ background workers when deals transition to `WON` or `LOST`, dynamically updating the vector space with real-world outcomes.

### 3. Dual-Stage SQL Pre-Filtering + Vector Cosine Distance
The contextual copilot does not search vectors blindly:
- Executes an SQL `JOIN` pre-filtering for records where `contact.stage = 'won'` or `ticket.status IN ('resolved', 'closed')`.
- Applies HNSW cosine distance ordering (`<=> :query_vector`) on the filtered subset.
- Ensures the LLM only synthesizes advice grounded in verified enterprise successes.

### 4. Human-in-the-Loop (HITL) Gateway Pattern
The AI is strictly an extraction and drafting assistant. Extracted CRM entities (contacts, deals, interactions) are rendered into a DaisyUI modal (`human_review_modal.html`) where sales reps inspect, modify, and explicitly commit the records to PostgreSQL. Direct unverified database writes by the LLM are forbidden.

### 5. Deterministic DAG Layout Engine for Text-to-Drawflow
The LLM generates high-level logical nodes and edges (`GeneratedWorkflowPlanSchema`). Python's `graphlib.TopologicalSorter` verifies acyclicity (`CycleError` prevention), and a deterministic coordinate builder computes `(x, y)` canvas positions and SVG wiring for Drawflow without client-side guessing.

## Consequences

### Positive:
- **Simplified Operational Footprint:** One unified LLM gateway (`LiteLLM`) replaces dual STT/LLM stacks.
- **Zero Vendor Lock-in:** Complete interchangeability between cloud providers (Groq, Gemini, OpenAI) and offline on-premise models (Ollama, vLLM).
- **Superior Sentiment Accuracy:** Audio wave processing preserves human emotional intent lost in flat transcriptions.
- **Enterprise-Grade Sales Guidance:** RAG responses are strictly biased toward winning sales patterns and resolved support tickets.
- **Compliance with AGENTS.md:** 0 Inline Scripts, Pydantic v2 validation, Annotated dependencies, and clean HTMX partial swaps.

### Negative / Trade-offs:
- Processing large audio files via cloud multimodal APIs consumes higher token bandwidth than pure text.
- Offline-only deployments require an audio-capable multimodal weights container (e.g., Qwen2-Audio) if voice notes are processed without internet access.
