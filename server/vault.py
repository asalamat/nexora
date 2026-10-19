"""The crew's long-term memory, read for them.

A small local model does not reliably open its own notes: asked about a customer it filed a fact in its own
store and never read the vault. So NEXORA finds the customer notes that a message mentions and puts them in
front of the agent as context. Read only; the agents write the vault themselves.
"""
import os
import re
from pathlib import Path

VAULT = Path(os.environ.get("NEXORA_VAULT") or Path.home() / "ObsidianVault" / "Hermes")
CUSTOMERS = VAULT / "NEXORA" / "Customers"
MAX_NOTES = 3
MAX_CHARS = 3000


def customer_context(text, log_as=None):
    """What the crew knows about the customers a message mentions, or an empty string: the structured
    records from the customer database first, then the free-form vault notes. log_as is an agent code;
    when given, the mention is noted in each customer's history."""
    import customers
    return customers.context(text, log_as) + _notes(text)


def _notes(text):
    """A block of the customer notes whose name appears in text, or an empty string."""
    try:
        files = sorted(p for p in CUSTOMERS.glob("*.md") if not p.name.startswith("_"))
    except OSError:
        return ""
    low = (text or "").lower()
    parts = []
    for p in files:
        name = p.stem
        if re.search(r"(?<![a-z0-9])" + re.escape(name.lower()) + r"(?![a-z0-9])", low):
            try:
                body = p.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                continue
            parts.append("--- Customer note: %s ---\n%s" % (name, body[:MAX_CHARS]))
        if len(parts) >= MAX_NOTES:
            break
    if not parts:
        return ""
    return ("Context from the crew's long-term memory (the customer notes in the Obsidian vault). "
            "Follow them; where a note says UNKNOWN, ask Ali instead of guessing.\n\n" + "\n\n".join(parts) + "\n\n--- End of notes ---\n\n")
