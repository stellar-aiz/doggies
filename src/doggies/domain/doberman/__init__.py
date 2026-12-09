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

Tags (Issue #90): a tag is a dog tag, a fixed set of fields saying what each
minutes file, work folder or data folder is. Its fields come only from the bundled
generic declaration (core/tags/generic.md, domain/common/tags.py); project
definitions are not read. tag.py holds the target-independent rules: which
fields the LLM is asked, the answer schema and its check, and the byte-preserving
composition that only adds missing keys and never rewrites a value. Every tag has
an id (utils/tag_id.py) that survives moves and copies of its file.
index_page.py renders the three indexes .doggies/index/{minutes,work,data}/ALL_INDEX.md
with one row format: "- {location} | id: {ID} | {key}: {value} | ... | latest: ...",
columns in declaration order, lists joined with " / ", empty columns omitted, newest
first, and the per-row byte limit (#3493). Only tags valid against the declaration
and carrying an id are listed. Each index is one file with no line count limit;
dogs must not read it whole but grep for the lines they need (#11).
minutes_index.py, work_index.py and data_index.py only hold each index's place,
title and intro. work_tag.py is the format of 3_Work/<work folder>/TAG.md before
Issue #90 (summary, continues), kept for commands/work/ until Issue #91; with
project_fields.py it is not used by the tags Doberman writes. data_tag.py keeps
the parts of the former data tag that bury still uses (the per-file questions for
naming a loose file and the mail headers).
definition.py validates the untrusted definition documents that remain
(MAINTENANCE.md and usecase definitions read through read_document, #3207).
maintenance.py validates a project's folder layout (MAINTENANCE.md under
.doggies/maintenance/{target}/ or directly under the target folder, #3393, #3613): an
organize method (month: Python files by year/month), a list of first-level folders and
the criteria for choosing a folder. A file in both places is rejected. It is untrusted
input: an invalid file is rejected
as a whole and nothing runs for that target. The LLM only picks one listed folder or
"undecided"; the machine builds the destination path and moves.
usecase_index.py validates a usecase definition (.doggies/doberman/definitions/usecases/
{usecase}.md, untrusted), matches its words against the location and the tag values
of each ALL_INDEX row without an LLM (Issue #90), and renders
.doggies/index/{usecase}_INDEX.md with those rows (#3351, #3572).
track.py selects and trims the user requests of other conversations, builds the
prompt, checks the evidence of the usecase candidates the LLM returns (real, distinct
conversations counted by the machine) and keeps .doggies/doberman/track.json, which
holds candidates and declined ones but never writes a definition (#3551).
"""
