"""M20 evidence-grounded CoWorker: natural-language questions answered only through allow-listed, read-only
analytical tools over the verified database records, with source citations, uncertainty and role-based access.

The interpreter (rule-based by default; optionally a LOCAL model via Ollama) may only choose one allow-listed tool and
its parameters. Answers are composed from the tool results by templates; every number in an answer is checked
against the retrieved records before it is shown. Nothing is written to the database.
"""
