"""Doberman domain: design principles for project context maintenance.

The project work has five verbs, one kind of change each (#3399): sniff reports
and writes nothing; tag fills missing metadata and never rewrites a value; bury
moves files into folders (by date, or by MAINTENANCE.md) and never overwrites or
deletes; patrol is the only composite (bury and tag in a fixed order); groom
deletes only what the user selects. The indexes are derived and rebuilt after
tag, bury and patrol. Every verb applies to minutes, work folders and data alike.
patrol --all (#3489) repeats patrol over every target until nothing is left to ask
and keeps the last run in a ledger (.doggies/doberman/patrol.json).

Conversation lifecycle and OS exclusion belong to the dog-neutral
commands/conversation_host.py and commands/session_lock.py. Doberman owns
minutes review, metadata and the display journal. Provider owns context. Separate
conversations may edit the same project; observed file differences never imply
exclusive authorship. Context writes use a fixed two-file, versioned Doberman
operation exposed to Claude and Codex through MCP; shared memory uses the
existing ProjectMemory operation. No imports from another dog.

minutes_index.py renders the one-line-per-minutes index
.doggies/index/minutes/ALL_INDEX.md from file names and frontmatter
deterministically, without an LLM and without file access (#3204, #3493).
index_page.py holds the index name, the per-line size limit and the column
truncation shared by the .doggies/index/ indexes (#3493). Each index is one file
with no line count limit; dogs must not read it whole but grep for the lines they
need, as the index head and the reading dogs' declarations say (#11). The old
continuation pages (ALL_INDEX_2.md, ...) are only recognised to be removed.
minutes_tag.py holds the common frontmatter keys, the values the machine decides,
the LLM output schema and its validation, and the byte-preserving composition used
to tag existing minutes with the common metadata (#3206). A tag is a dog tag: a
fixed set of fields saying what each file is.
work_tag.py is the canonical format of 3_Work/<work folder>/TAG.md (summary and
continues; the status field was dropped in #3308), which Husky writes first
(#3242). It holds the validation, the rule that Doberman only fills empty fields and never rewrites a value, the machine
fields counted from the file list, and the LLM output schema. work_index.py
renders .doggies/index/work/ALL_INDEX.md (one line per work, #3569) from them and
derives successors from continues (#3210).
definition.py validates a project's maintenance definition
(.doggies/doberman/definitions/{target}.md, #3207). It is untrusted input: it can
only add fields and judging criteria, never change the operation, the write
target, tools or models. An invalid definition is rejected as a whole and
nothing runs. Project-specific minutes fields live under project_fields.
data_tag.py holds the rules for the tag of one data folder (2_Data/<folder>/TAG.md:
the folder fields, one line per file or a summary per kind, the LLM output schemas,
the fields a user corrected, the latest of a topic), and data_index.py renders the
one-line-per-folder index .doggies/index/data/ALL_INDEX.md from the tags (#3501).
maintenance.py validates a project's folder layout (MAINTENANCE.md under
.doggies/maintenance/{target}/ or directly under the target folder, #3393, #3613): an
organize method (month: Python files by year/month), a list of first-level folders and
the criteria for choosing a folder. A file in both places is rejected. It is untrusted
input like a definition: an invalid file is rejected
as a whole and nothing runs for that target. The LLM only picks one listed folder or
"undecided"; the machine builds the destination path and moves.
project_fields.py holds the shared rules for writing a definition's fields under
project_fields: a field is missing only when its key is absent, appended lines
never change existing bytes or values, and unusual forms are left alone (#3255).
Minutes, data metadata and the work folder TAG.md use it; in TAG.md only Doberman writes
project_fields, and Husky keeps it.
usecase_index.py validates a usecase definition (.doggies/doberman/definitions/usecases/
{usecase}.md, untrusted like a definition), matches its words against the data tags,
minutes and work without an LLM, and renders .doggies/index/{usecase}_INDEX*.md with the
ALL_INDEX lines of each target (#3351, #3572).
track.py selects and trims the user requests of other conversations, builds the
prompt, checks the evidence of the usecase candidates the LLM returns (real, distinct
conversations counted by the machine) and keeps .doggies/doberman/track.json, which
holds candidates and declined ones but never writes a definition (#3551).
"""
