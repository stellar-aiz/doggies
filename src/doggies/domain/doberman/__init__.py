"""Doberman domain: design principles for project context maintenance.

The initial onboard workflow runs catchup without file maintenance and lets it
search the unread minutes once for answers to its questions (Issue #289). It creates
only the missing key-context files, from confirmed facts and from held proposals the
user approves, and never changes an existing one; the files themselves are the only
record of completion (Issue #292). Routine updates and user dialogue belong to reframe.

File maintenance has five operations (#3399): sniff reports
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

Tags (Issue #90): a tag is a dog tag, the id and values of one object (a minutes
file, a work folder, a data folder or a routine), kept with the object (the head
of the minutes file, or TAG.md in the folder). Types and properties come only from
the bundled object types (core/object_types.yaml, domain/common/object_types.py);
project definitions are not read. Reading and writing a tag (read_tag, write_tag,
replace_id) and the index line format (index_path, index_line, index_rows) are
shared in domain/common/. tag.py holds only what is Doberman's own: the state of a
tag seen by maintenance, which properties the LLM is asked (participants only for
a new minutes tag, topics whenever empty), dates from names, the H1 title, topic
normalisation, the answer check and the prompt. Every tag has an id
(utils/object_id.py) that survives moves and copies of its file. index_page.py
holds the head of the four indexes .doggies/index/{minutes,work,data,routine}/ALL_INDEX.md
(generated mark and reading guide), the order (newest date first, undated last,
then by path; no latest mark), the duplicate-id decision against the previous
index and the broken-reference check of id properties (previous work against the
work index, used routine against the routine index). Only tags valid against the
object types and carrying an id are listed. Each index is one file with no line
count limit; dogs must not read it whole but grep for the lines they need (#11).
The title and intro of each index are one table in
index_page.py (PAGES); the place of each index comes only from the shared
index_path. Doberman never writes routine tags (work routine-id does); it only
collects them. work_tag.py only counts what a work folder's file list decides
(created time, versions, latest outputs; never written to TAG.md); the tag itself
is read with tag.py (Issue #106). data_tag.py keeps
the parts of the former data tag that bury still uses (the per-file questions for
naming a loose file and the mail headers).
definition.py validates the untrusted definition documents that remain
(MAINTENANCE.md read through read_document, #3207).
catchup.py (Issue #273) holds the output rules of the read-only comparison of minutes with the key
context: the current text and every piece of evidence are a source number and a line range, the machine
takes the text, date and path from the input (Issue #279), and one broken citation rejects the whole output. The catchup
verb (Issue #274) only shows the result: it writes nothing to the project and calls no other verb.
maintenance.py validates a project's folder layout (MAINTENANCE.md under
.doggies/maintenance/{target}/ or directly under the target folder, #3393, #3613): an
organize method (month: Python files by year/month), a list of first-level folders and
the criteria for choosing a folder. A file in both places is rejected. It is untrusted
input: an invalid file is rejected
as a whole and nothing runs for that target. The LLM only picks one listed folder or
"undecided"; the machine builds the destination path and moves.
"""
