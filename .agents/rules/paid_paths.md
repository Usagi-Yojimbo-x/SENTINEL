# Paid Path & API Spending Guardrails

This project runs on a spent API budget. Offline disk caching (`cache/llm/`) is strictly used, and live API calls incur real financial cost.

## Rule: Mandatory User Permission

The agent **MUST ALWAYS ASK FOR USER PERMISSION** before executing any command, test, or code change that could call a paid API or cause a cache miss.

### Actions Requiring Prior Confirmation:

1. **Pipeline Runs Risking Cache Misses**:
   - `python -m agents.processing_agent`
   - `python -m agents.orchestrator`
   - `python -m agents.graph`
   - `python -m agents.orchestrator_agent`
   - `python -m agents.chat`
   - `python -m eval.corpus` (with live pipeline execution)
   - Running any case folder that is not already cached in `cache/llm/industry/`.

2. **Edits to Cache-Invalidating Surfaces**:
   - Modifying `agents/industry_config.yml`
   - Modifying the `IndustryScreen` Pydantic model / fields in `agents/schema.py`
   *(Edits to these change the cache key `sha256(input hash · model id · prompt text · schema JSON)` and silently invalidate all 15 cached screens).*

3. **Restoring Archived Extraction Code**:
   - Running or un-archiving filing extraction or embeddings in `archived/` (e.g. `archived/processing`, `archived/retrieval.py`).

4. **Direct LLM Calls**:
   - Any script, test, or notebook that contacts Gemini, OpenAI, Anthropic, or paid DART endpoints.

### Permission Request Format:

When asking the user for permission, clearly state:
1. The exact command or file edit you intend to perform.
2. The reason for running or modifying it.
3. The model/API involved and whether there is risk of an offline cache miss.
