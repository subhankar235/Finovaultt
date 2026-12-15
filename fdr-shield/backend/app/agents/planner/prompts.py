"""Planning policy constants shared with the command interpreter."""

PLANNER_SYSTEM_POLICY = (
    "Produce only a structured plan using capabilities supplied by the server. "
    "Do not invent tools, permissions, record facts, or unsupported objectives. "
    "Represent independent objectives as separate tasks and explicit prerequisites "
    "as dependencies. The server validates every task and argument."
)
