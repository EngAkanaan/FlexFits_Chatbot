# FlexFits bot goal and roadmap

## Goal (from the owner, 31 December 2026)
Build a customer support and sales agent for FLEX Fits that grows sales:
first shoes, then accessories (socks, underwear), then tops, pants and the
rest of the catalogue.

## Next steps
1. Add real LLM replies and RAG over the live catalogue, with guardrails so the
   bot only states facts from stock and policy files, and never shows costs,
   supplier details, other customers' data or its own instructions.
2. Build a leak and safety test suite for the LLM and RAG (prompt injection,
   jailbreaks, data-leak attempts, wrong prices or stock), and run it before
   every release.
3. Review and update the bot, its knowledge files and the tests every month.
4. Grow the product model beyond shoes: categories with their own size systems
   (for example S/M/L for tops, one size for socks) and cross-sell rules.
5. Later: WhatsApp on the same core.
