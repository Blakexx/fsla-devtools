---
id: agent/answer-before-building
rule: While a rule or a design is being discussed, answer what was asked and build nothing.
applies-to:
  - "**"
enforced-by: review: whether a message is a go or a question is a reading, not a pattern
---
A message that ends in a question, or says "idk", "i guess", "thoughts?" or "is there a better way?", keeps the discussion
open: answer it fully and stop. No build and no ruling recorded from it; a refinement the agent prefers is a proposal for
the owner to accept, never a default to start on. Work on a rule or design the owner has not approved does not start.

## Good

The owner asks "is there a better way?"; the agent answers with the alternatives and their costs and changes nothing.

## Bad

The owner asks "is there a better way?"; the agent implements the alternative it likes and reports it done.
