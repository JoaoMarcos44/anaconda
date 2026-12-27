# Python module guide

Use the public modules below as entry points. Their internal components keep different kinds of changes separate. The regular source reader enforces `snapshot.MAX_FILE_BYTES` (48 KiB) per file before pagination. An explicitly targeted conversation has different limits. Splitting a file lets the regular reader open one responsibility without increasing either budget.

## Review lenses

Use `anaconda_harness.lenses` for catalog lookup, selection and rendering. The catalog remains in `anaconda_harness/lenses.json`. The private package `anaconda_harness/_lenses/` contains the implementation.

| Task | Starting point |
| --- | --- |
| Check catalog structure and model fields | `catalog.py` |
| Understand line joins, masks and call boundaries | `syntax.py`, `operands.py` |
| Trace an assignment, scope or constant | `scopes.py`, `constants.py` |
| Inspect work accounting and cached file summaries | `index.py`, `summaries.py` |
| Follow one file through selection | `scan.py`, `prefilter.py`, `controls.py` |
| Trace helper results | `value_flow.py`, `helpers.py` |
| Track path expressions | `path_values.py`, `path_checks.py`, `path_joins.py`, `containment.py` |
| Track fields and presentation | `response_fields.py`, `field_types.py`, `redaction.py` |

The public selector builds one index per selection and passes it through the file scans. Keep state on that index. The modules use explicit imports. Two function-local imports in `helpers.py` let nested return expressions reuse the normal statement and value checks. They run only after module initialization.

The selection tests compare ordered evidence and enforce work budgets. Run them sequentially. For example, with the test dependencies installed, run the following from the repository root.

```sh
python -m pytest -q tests/test_lenses.py tests/test_lenses_controls.py
python -m pytest -q tests/test_lenses_recall_7b.py tests/test_lenses_cycle8_helper.py
```

## From a question to a caller

| Task | Starting point |
| --- | --- |
| Match named functions, qualified mentions and changed definitions | `question_mentions.py` |
| Follow module aliases and retain the lines proving a call | `caller_evidence.py` |
| Trace a focused slice, data flow and member pruning | `question_focus.py` |
| Map source lines, mask comments and literals, compact rows | `source_layout.py` |
| Resolve names across authorized files or explain an omission | `cross_file.py` |

`question_focus` and `cross_file` keep the existing entry points. Layout operations work with text in memory. Inventory access and the per-question dependency cache stay in `cross_file`. The layout, caller and definition passes share the same per-line scan bound.

For Python callers, standalone comments are excluded before measuring neighboring strings. The caller window can use a spare line for a short return of the assigned result, including a name in a tuple. The return takes one of the five slots after the direct assignment. It can follow up to four one-line assignments of string or byte literals to other names, even across comment blocks. A write to the result or an intervening computation ends the match. A new return outside the original window is optional so it cannot evict the call. Check the selected lines with the `returns` suite and the fallback one byte below the full size with the caller window tests.

When several callers compete, `context_callers.py` first tries each call with its direct result in mention order. It then retries shorter choices for callers that did not fit. Optional text comes last. A compact choice can drop a simple returned name or tuple while retaining the complete call, including any alias assignments and reexports. A second call, an inline note or a shared statement keeps the return intact. The approval chain contains the same compact option for longer follow-ups. The privacy check covers each distinct path and complete source text once per selection, including every reexport. The check expires before the next selection.

## Slices and language parsers

Use `slicing.py` for named Python excerpts, statement slices and committed slices. The Python passes have separate responsibilities.

| Module | Owns |
| --- | --- |
| `python_bindings.py` | Parsing, lexical bindings, annotation references and direct helper spans |
| `python_closure.py` | Same-file dependency closure, member state and references to other files |
| `statement_graph.py` | Control flow, statement origins and the backwards slice |

`typescript_context.py` owns the host side of isolated parsing for TypeScript, JavaScript, Go and Rust. `script_definitions.py` finds the function forms of scripts, such as arrows, object members and exports, without a parser. `other_definitions.py` does the same for C#, PHP, Kotlin, Swift and Dart, `c_definitions.py` for C and C++, and `ruby_definitions.py` for Ruby. `name_definitions.py` uses these readers to find a declaration in the whole scope for `/buscar defs:`, `name_imports.py` does the same for `imports:`, `text_search.py` counts the lines of a plain text search, and `nested_functions.py` finds the function that holds an inner one. `project_context.py` answers a question about the project as a whole with its README, folders and key files. `type_context.py` answers a question about a class or another type with its declaration, and `focus_experiment.py` holds the disabled question focus. `evidence_views.py` draws the terminal screens of a saved review and `architecture_view.py` the one of `/arquitetura`. `project_graph.py` builds the map of that screen: `architecture.py` resolves the imports of Python and `import_links.py` the ones of the other languages. `review_order.py` decides which files of a large scope a review reads first. `lens_scope.py` and `rule_scope.py` look for lens signals and rule findings in the files that a review or an analysis leaves out. `indirect_tests.py` follows the callers of a function up to the tests. It selects the installed grammar location, enforces the input and time limits, and checks the results. The isolated worker in `_syntax/worker.py` loads a selector only for a requested language. The selectors share byte spans, line numbering and field writer limits in `_syntax/common.py`. Batched requests parse each source once and preserve the order of targets.

## Conversations

`conversation.py` controls the active session. It chooses the route, fits the message history, checks which source rows were confirmed and submits the prompt. Its public settings, scope and context types remain importable from the same module.

| Task | Starting point |
| --- | --- |
| Fit the message history in the prompt and tell what a confirmation covered | `chat_prompt.py` |
| Check operator text before dispatch, recall, compaction and storage | `prompt_privacy.py` |
| Read one hidden question and send only the unmarked text in an isolated chat | `private_prompt.py` |
| Inspect settings, revision identity, source envelopes or byte accounting | `chat_context.py` |
| Interpret a file, symbol, signature or traceback in a question | `question_target.py` |
| Select a language-specific target excerpt and fit dependencies | `target_context.py` |
| Select whole files, cited data or version metadata | `context_files.py` |
| Infer a target, locate callers or merge supporting lines | `context_callers.py` |
| Find the files a question or a search is about in a scope larger than one capture | `scope_lookup.py` |
| Rank files by the words of a question that names no code | `word_ranking.py`, with the words in `question_words.json` |
| Send the functions of those files, or tell a follow-up from another subject | `word_context.py` |
| Answer a question about the whole project | `project_context.py` |
| Answer who imports a file, what it imports and which imports are circular | `dependency_context.py` |
| Answer about the folders that a question names | `folder_context.py` |
| Answer how to run, test, build, install or configure the project, and list the environment variables that it reads | `howto_context.py` |
| Name the packages from outside that the code imports | `external_imports.py` |
| Send the documents that a question names | `document_context.py` |
| Keep what a console session already read from Git and what the parsers answered, so each command starts fewer programs | `git_cache.py` |
| Share one Git object reader for file sizes and selected content until a question is ready for confirmation | `git_batch.py` |
| Suggest the file for a name without its folder, a typo or a function name | `nearby.py` |
| Compile a regular expression when it is first used, to open the program faster | `lazy_re.py` |
| Turn paths typed as in Windows, or with other letter case, into the ones of the commit | `path_spelling.py`, `question_target.posix_paths` |
| Recognize two ordinary words as functions, in a comparison or a patch request | `plain_names.py` |
| Find what a short question such as `quem chama?` is about | `follow_up.py` |
| Send the lines that a question cites | `line_context.py` |
| Read the places, the code and the functions in the text of a pasted error, or shorten a long one | `error_text.py` |
| Find the places of a pasted error in the commit and send the code around them | `error_places.py` |
| Find the lines that give a value to a name, for `qual é a porta padrão?` | `value_lines.py` |
| Say why a cited file is not in the sources | `cited_files.py` |
| Take a finding of a saved review to a question or a patch request | `finding_request.py` |
| Answer when or by whom a function or a file was changed | `name_history.py` |
| Recognize a question about who uses a name | `question_usage.py` |
| Select the places that use a name | `usage_context.py` |
| Outline a file that does not fit the budget | `file_overview.py` |
| Send part of an oversized file or say what stayed out | `partial_sources.py` |
| Find a possible secret, and tell it from a text about one | `privacy.py`, `credential_text.py` |
| Tell which sources were edited after the commit | `worktree.py` |
| Recognize a question about a commit, a branch or pending edits | `question_changes.py` |
| Offer the code when a question is about it and the sources are off | `source_offer.py` |
| Answer a line that asks for something the model cannot do, such as running the tests | `asked_actions.py`, and `stray_input.py` for a lone word or ID |
| Select the lines that a commit or a branch changed | `changes_context.py` |
| Add who uses the changed or removed names | `changes_impact.py` |

During one context build, `python_parsing.py` can reuse up to four successfully parsed Python modules. The key is the exact text passed to the parser. The regular per-file byte limit applies to cache admission, even if the targeted reader supports a larger file. Treat the trees as read-only. Expression parsing is independent. The cache closes before confirmation or transport and on cancellation. Caller import maps stay with their authorized inventory. Each function still gets a separate local scope.

When changing selection, compare the final prompt at several budgets. Include a follow-up question that reuses the same context and one that changes the caller. Source approval applies to specific rows at a specific revision.

## Patches

| Task | Starting point |
| --- | --- |
| Tell a patch request from a question | `development_intent.py` |
| Continue the subject of the conversation, as in `corrija isso` | `patch_follow_up.py` |
| Ask for the patch of a finding, and show which patches a finding has | `finding_request.py`, `finding_patches.py` |
| Put a function of the answer in a file that is not Python, as in `aplique isso` | `apply_answer.py` |
| Choose the files of `corrija esse erro: …` | `error_request.py` |
| Choose the files of a request, and the part that goes of a large one | `development_targets.py`, `patch_sources.py` |
| Decide what the new tests have to prove | `patch_kind.py` |
| Write the prompt and read the reply | `patch_prompt.py` |
| Validate a diff before it reaches Git | `patching.py` |
| Test and apply a reviewed patch | `implementation.py`, `sandbox_git.py` |
| Return the files of the project when an application stops halfway | `kept_files.py` |
| Show the request, the diff and the confirmations | `development_flow.py`, `patch_ui.py` |

## Local ledger

Use `ledger.py` to save or load a report. It also exports the existing names for recording attempts, patch transitions and labels. The profile uses SQLite by default and SQLCipher when encrypted.

| Task | Starting point |
| --- | --- |
| Open a profile, check the base schema or serialize one value | `ledger_store.py` |
| Prompt for a profile password and open an encrypted session | `profile_cli.py`, `encrypted_profile.py` |
| Convert an existing profile and move its RSI journal into the database | `profile_conversion.py`, `encrypted_journal.py` |
| Continue with the history of a project that changed folder | `moved_profile.py` |
| Create a table or change one that is already in use | `ledger_schema.py`. Append a numbered step and never edit a published one |
| Record an audit attempt, a conversation receipt or an interrupted operation | `ledger_attempts.py` |
| Read patch history or check a state transition | `ledger_patches.py` |
| Look up a label by finding or a finding by label | `ledger_classes.py` |

Saving a completed audit still records its metrics in the same transaction as the report. Lookups of missing profiles stay read-only. Preserve the stored state names, JSON fields and SQL statements when reorganizing these modules. Check the old and new readers against the same temporary database, including a Unicode path.

## Shell and interactive console

`repository_actions.py` runs every operation over a commit: policy, search, index, local analysis, comparison, plan, privacy preview and audit. The command line and the console both build a `RepositoryRequest` and call `run`. The module reads no arguments and prints nothing, and its errors reach the caller unchanged. Add an operation there first, then expose it in `cli.py` and `terminal.py`. The console does not import `cli.py`.

`providers.py` is the only module that sends a prompt. `providers.get(name)` returns the Codex or the Claude Code adapter, and both offer `complete`, `audit`, `audit_prompt`, `require_audit`, `capabilities` and `installed_path`. Isolation, login and event checks stay in `codex.py` and `claude_code.py`. To add a client, write its module, add an adapter to `PROVIDERS` and its entries in `review.py`. `tests/test_providers.py` fails if another module calls a client directly.

`cli_arguments.py` builds the argument parser, handles shell path conversions and translates aliases. Canonical spellings, parameter translations and command descriptions remain in `commands.py`. Use `cli.py` to follow a one-shot invocation into a service.

`terminal.Session` owns session state, including the current repository, history, approval flow and navigation. Its command handlers operate on that same session.

| Task | Starting point |
| --- | --- |
| Dispatch one command, change options or restore a checkpoint | `terminal_dispatch.py` |
| Bring back a recent command or a canceled question with the up arrow | `console_history.py` |
| Repeat the line that failed when the person types `tente de novo` | `retry_line.py` |
| Show the excerpt of `/fatiar` | `terminal_slice.py` |
| Draw the Markdown of an answer and number its code blocks | `answer_ui.py` |
| Put text in the clipboard of Windows, macOS or Linux | `clipboard.py` |
| Keep a pasted text in one piece in the Windows console | `windows_input.py` |
| Explain why the Codex client failed | `codex_failures.py` |
| Read the report of a review and put each quote at its line | `review_answer.py` |
| Select a complete range of lines for a large file and restore original line numbers after verification | `review_excerpt.py` |
| Inspect a prompt preview, a source confirmation or cache use | `terminal_chat.py` |
| Change the provider, the model, the effort, the focus or the size limit | `review_options.py` |
| Choose the interface language or translate a message | `i18n.py`, with the texts in `ui_pt.json` and `ui_en.json` |
| Spell the next step of a message for a shell, such as `anaconda patches` or `--scope` | `shell_hints.py` |
| Load saved reports, history or decisions | `terminal_history.py` |
| Render a plan, report, source listing or search result | `terminal_reports.py` |
| Format shared labels, help, completion and diagnostics | `terminal_views.py` |

The reader test checks the size of each shipped Python module, including subpackages, against the regular source limit. This is a file-size check. Source type, scope and privacy decisions still apply independently. The Java parser is a single-file Java 17 source program with separate packaging requirements.

## Python calls and their evidence

`retrieval.py` ranks search hits and reports coverage. `python_calls.py` resolves Python calls for both search and prompt selection. It follows direct imports, a single explicit reexport and simple assignments to one or more names.

`python_flow.py` walks one lexical scope. It orders assignments, calls and loop targets and keeps iteration variables separate from the enclosing function. The walk reports changes to `_CallScope` in `python_calls.py`, which resolves names at their point of use and keeps the module index. Both consumers share these steps.

`name_uses.py` answers `callers:` for methods and for the other languages, by the name in code. `path_completion.py` supplies the paths of the Tab key.

`python_callers.py` answers `callers:` for a whole scope. It scans every Python blob for the name, parses only the files that write it and lists each body that can call something: functions, methods, nested functions, lambdas, declaration headers and the module or class body. `Resolver` applies `_CallScope` to one body and adds two rules of its own, the names of the enclosing functions and the imports inside a branch. Prompt selection does not use these two rules. The scan keeps nothing on disk. Reading 20 MB of blobs takes about 0.1 s, less than validating a saved index would justify. When the scan cannot finish, `retrieval.py` answers from one capture.

For a single Python function name, hybrid search processes that function before spending the relation limit on partial matches. Whole lexical hits keep priority. Destinations reached from the named function follow, with those origins first within each destination. Check both the bounded JSON output in `retrieval.py` and the two origins shown in the console by `terminal_reports.py` and `terminal_dispatch.py`.

For `--search --format compact`, `search_locations` in `retrieval.py` receives only the filtered search result. Keep links directional and preserve the search order, commit identity, scope, coverage counts and limits. A path index starts at zero. A source line starts at one. Expanding every coordinate in the compact response should give the same locations as the standard JSON.

When moving a function to another module, keep a stable import at the old public path. For example, `planning.py` reaches `physical_lines` in `python_bindings.py` through `slicing.py`. The `facades` suite covers this pattern. The search destination is the definition. The prompt also shows the specific lines forwarding that name.

`_ImportIndex` inspects a potential forwarding module on demand and remembers its direct exports for one inventory. It checks those exports against the original definition set, so another reexport cannot extend the chain or create an import cycle. If the caller changes the original member, the first explicit load of the forwarding module can prove an earlier capture. A later import of the same public name then needs that earlier load as evidence.

`python_aliases.py` tracks the values visible during module initialization and records the import and source lines behind each copy. The `lifetime` suite covers names that are deleted or rebound after use. Inside functions, the `locals` suite checks that each right-hand side sees the previous value until the store takes effect. The ordered walk tracks copies only when it can account for every binding of that local name. Copying a module preserves its identity. Capturing a member preserves its value at that statement. For the `chains` suite, check the right-hand side once before binding any target. The statement contributes its lines once to each proof, regardless of the number of targets. A later member write affects a call through the module, while an earlier capture remains valid.

The `imports` suite follows local imports, copies and later imports of the same name in statement order. A direct import clears any copy held under its own name. For a conditional write, use the module in scope when the enclosing statement starts. This accounts for a later loop iteration without invalidating calls in preceding statements.

The `reimports` suite switches a local name between different sources. Within a function, resolve each direct import at its own statement, then look up the applicable binding at each call, copy or member write. Record the changed member on the object that received the write. A new module under the same name can still supply its own member. Keep conflicting module-level bindings and competing roots of unaliased dotted imports unresolved.

The `branches` suite checks changes to those imports and to direct copies in compound statements. Collect conditional stores during the lexical walk. Before visiting alternative or repeated paths, retain possible objects for member writes and withdraw the proof of a direct call. A subsequent direct import or assignment can establish a known binding. The set of possible objects never proves a call by itself. Comprehension variables shadow the outer receiver only inside their iteration scope.

The `headers` suite separates one-time expressions from block effects. In `python_flow.py`, visit direct `if` tests, `match` subjects, loop iterables and context managers before applying possible changes from the body. A generator defers its calls except for the first iterable. Sibling expressions still see the original binding unless an earlier write could have changed it. A `while` test can observe the previous iteration.

`caller_evidence.py` collects the lines that justify the link, including assignments and import statements. For changes to binding rules, check both search directions and the actual lines in a budgeted preview. The `aliases` suite includes negative controls for shadowing, iteration variables and changed members. The `exports` suite holds the caller fixed and varies the package initializer. Assignments in the forwarding module and the caller share the same limit of 16 lines per chain. Beyond that limit the resolver can still track a member write by object identity. It cannot use the incomplete chain to establish a call or a reexport.

## Offline Purple Team exercises

| Task | Starting point |
| --- | --- |
| Declare command options, enforce a single source and choose an output format | `purple_cli.py` |
| Register a suite, preserve catalog order and select IDs | `purple_scenarios.py` |
| Set a pair’s expected lines and exclusions | `_purple_cases/__init__.py` |
| Cover basic calls and known regressions | `_purple_cases/core.py` |
| Exercise local imports, copies and changes of binding | `_purple_cases/aliases.py` |
| Check module initialization, chained copies and reexports | `_purple_cases/exports.py` |
| Specify which caller lines belong in the prompt | `_purple_cases/context.py` |
| Measure search and previews in temporary repositories | `experiment_purple.py` |
| Keep measured positions and costs, reconstruct fixture files and check source ranges | `purple_evidence.py` |
| Calculate precision, recall and paired errors | `paired_controls.py` |
| Validate saved results, build replay commands and compare revisions | `purple_reference.py` |
| Sum the two previews for each pair and check growth limits | `purple_costs.py` |
| Rank passing budgets and retain failure IDs in a compact JSON view | `purple_summary.py` |
| Show scores, costs and source ranges in the terminal or on a local page | `purple_report.py`, `purple_html.py` |

Add a pair to the catalog once. Both the CLI and the combined suite use that registry. Keep the question and call site comparable across the two controls. Scenario text is inspected as source. It is never executed. Check new pairs against a known revision before changing the selection logic. Run the existing suites separately to confirm that their input digests and results still match.

For a single saved pair, `--from-report` rebuilds the measurement from the recorded coordinates and costs. For multiple pairs it checks the stored aggregates. With `--keep-evidence`, the multi-pair report also records coordinates and a digest of the selected fixtures. Validate all observations against the catalog and recompute the whole report before extracting one pair with `--inspect`. Check externally supplied hashes against the complete input files.

For `--failed-only`, derive the IDs from the source report. Validate the entire reference before rebuilding its measurements for those same IDs. The reference can have a different set of failures. A saved selection needs observations to reconstruct costs and commits. Defer loading the tokenizer for a fresh run until the reference and its options pass validation.

A fresh measurement with `--repeat` exercises the installed search implementation. It preserves the saved IDs, budgets and token method. A rerun of the full selection verifies the combined input fingerprint from new Git commits. A smaller `--failed-only` selection has a new fingerprint, which can also be verified when the original records all controls. Derive failures from validated group signals and use only catalog scenarios for measurement.

Presentation is independent of measurement. The compact view refers to the original measurement by its digest. Keep the original JSON for later comparisons. Both live measurement and chat use `source_budget` to account for instructions, serialized question and separator before fitting source.

## Focused regression tests

`tests/_lens_cases/` holds static controls for the lens tests. The four lens test files keep their test names and parameter IDs. The prefilter equivalence check still exercises the combined case sets. Shared Git sessions, Java repositories and pytest receipts are in `session_support.py`, `java_support.py` and `benchmark_support.py` under `tests/`.

When replaying a test by its old filesystem path, use the same function name and parameter suffix in the corresponding file below. Historical receipts keep the path from the version they measured.

| Original file under `tests/` | Cases moved | Current file under `tests/` |
| --- | --- | --- |
| `test_session_evidence.py` | Caller windows, comments, label budgets and adjacent statements | `test_caller_windows.py` |
| `test_function_lexical_context.py` | External names, nested scopes and comprehensions | `test_python_lexical_scopes.py` |
| `test_java_context.py` | Method proposals, quoted targets and name resolution | `test_java_method_routing.py` |
| `test_benchmark_suite_comparison.py` | Assertion sites and strict failure comparisons | `test_benchmark_assertion_evidence.py` |
| `test_benchmark_suite_comparison.py` | Pytest outcomes, parameters and subtests | `test_benchmark_pytest_outcomes.py` |

Use `python -m pytest --collect-only -q -k function_name` to locate a case in a checkout. To compare test outcomes across revisions, account for moved paths explicitly. A matching test count alone cannot establish that two runs exercised the same cases.
