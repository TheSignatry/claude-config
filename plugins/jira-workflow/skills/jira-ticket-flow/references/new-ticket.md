# A new ticket in the queue

Read this before queuing a row with a `new_ticket`: a `split`, or a ticket drafted because no ticket fits the work.

Give the row `ticket: "NEW-{n}"` and write `new_ticket` in the shape the queue page can create:

```json
{"project": "PROJ", "type": "Task", "summary": "...", "description": "...", "labels": ["web"],
 "assignee": {"accountId": "..."}, "parent": "PROJ-1",
 "links": [{"type": "Blocks", "inward": "NEW", "outward": "PROJ-140", "wording": "blocks"}]}
```

- `labels` starts with the `labels` of the repo the work is in, from the settings (`settings.py show`), plus any the user asks for.
- `NEW` in a link is the ticket being created. Exactly one end of each link is `NEW`; the other is a ticket that exists.
- `type` is the link type's name, from `listJiraIssueLinkTypes` (find it with `discover`, run it through `executeRead`). "implements" is `Polaris work item link`.
- The inward ticket is the one the wording starts from ("NEW blocks PROJ-140").
- A link to another `NEW-n` ticket waits for Claude until that ticket exists.
- A link to someone else's ticket gets a flag (rule 3).
- A row with links is Claude's to carry out (queue step 5c): the page creates only tickets without links. So is a row with a comment, status move, or field edits. A comment naming the new key is its own row, drafted once the ticket exists.
- The description is a new ticket description: review it for its readers and end it with the disclosure line.
