# Skills and context guide

ANACONDA's skills are built-in review focuses. A focus adds guidance for your next questions and reviews. Type **`/skill`** or **`/skills`** to see the active focus and a short explanation of each choice. On a narrow screen the explanation follows the highlighted row. **`/help skills`** compares all 13 choices without opening the picker. Use **`/help skills all`** for the full tutorial.

In **`/skill`**, **`/models`** and **`/effort`**, use the arrow keys, type a number or start typing a name. For example, type **`code-r`** for **`code-review`**. If several choices match, press **Tab** for the next match or **Shift+Tab** for the previous one. Press **Enter** to confirm, or **Esc** to cancel. An empty line also cancels.

Choose a focus with **`/skill NAME`** or its shortcut from the table. Use **`/help NAME`** to see an example or **`/help NAME all`** to read the full instructions. Both leave the current focus unchanged. The active focus appears beside the model when space allows. You can always check it with **`/skill`** or **`/context-window`**.

Changing the active focus, including turning it off, starts a new chat and clears the previous turns and cached context. Keep any details you need before changing focus.

Type **`/`** and press Tab to see commands in English. The tutorial and context tools appear first. Try **`/mod`** and press Tab to see **`/model`** and **`/models`**. For a legacy spelling, keep typing until the prefix is unique to that language. Use **`/help keys`** for keyboard shortcuts and accessibility settings.

| Shortcut | Review focus |
| --- | --- |
| **`/context-builder`** | Identify relevant contracts and gaps in the supplied context. |
| **`/threat-modeling`** | Describe assets, trust boundaries, and expected protections. |
| **`/security-invariants`** | Compare documented security properties with conditions checked by the code. |
| **`/code-review`** | Review contracts, edge cases, and error handling, then suggest local fixes. |
| **`/permission-audit`** | Check how authorization decisions use the identity and requested resource. |
| **`/data-isolation`** | Follow identity through access decisions, cite enforcement, and compare recorded controls for different identities. |
| **`/path-validation`** | Compare the allowed path with the representation used by the code, including normalization and links. |
| **`/redirect-credentials`** | Review origin and redirect rules for restricted fields using synthetic labels. |
| **`/evidence-review`** | Check whether citations support observations and identify missing information. |
| **`/paired-evidence`** | Compare a recorded positive case and negative control, distinguishing false positives from omissions. Mark the result inconclusive if either record is missing. |
| **`/false-positive-check`** | Look for validations, contracts, and alternative explanations that could rule out a hypothesis. |
| **`/regression-review`** | Identify behaviors a fix must preserve and corresponding test cases. |
| **`/responsible-disclosure`** | Prepare a maintainer-facing observation with minimal evidence, uncertainty, and a fix. |

For example, use this sequence in the interactive console.

1. Enter **`/help code-review`** to see a sample question. For the full instructions, type **`/help code-review all`**. You can complete `all` with Tab.
2. Enter **`/code-review`**, or **`/skill code-review`**, to select the focus.
3. Enter **`/ask Which tests should cover the empty input case?`** to send the question to the selected provider. Opening the tutorial and selecting the focus are local. If prompted, check the destination, model and selected sources. Type **`yes`** to approve or press Enter to cancel. Git source approval covers later questions with that selection. Use **`/context off`** to turn off Git sources and start a new chat.
4. Enter **`/skill off`** to return to general assistance and start a new chat.

Run **`anaconda skill`** or **`anaconda skills`** in a terminal to open the menu directly. Redirecting the output or running **`anaconda --format text skill`** prints the tutorial. A selection such as **`anaconda skill code-review`** applies only to that command. To begin an interactive session with the focus active, run **`anaconda --console --skill code-review`**. Scripts can use **`anaconda --skills --format json`** for the mapping from focus IDs to their instructions.

## Manage chat history

Use **`/compact [preview] [keep N]`** to shorten older turns locally. A turn is one question and its answer. The default is **`/compact keep 1`**, which keeps the latest full turn. Choose an integer from 0 to 8 to keep up to that many recent turns in full. Type **`/compact keep`**, add a space and press Tab to see what each value does.

**`/compact preview`** shows the potential savings without changing the chat. If you have only one turn, use **`/compact preview keep 0`** to see what shortening that turn would save. Use **`/compact preview keep 2`** to preview a longer history with the two most recent turns intact, then **`/compact keep 2`** to apply it.

Older turns become short excerpts. Long questions and answers keep their beginning and end, with a gap marked by `...`. Excerpts preserve indentation and spaces inside code. Details can be lost and the full turns cannot be recovered from the compacted history. ANACONDA keeps up to eight excerpts within a 4,096-byte serialized limit. It drops the oldest excerpts first. Compaction leaves Git sources unchanged. If there is nothing eligible or the result would not save space, the chat stays unchanged.

The local privacy check can block compaction when it detects potentially sensitive text in older turns or the resulting excerpts. If compaction is blocked, **`/clear`** discards the chat and cached context. In an interactive session, **`/clear keep 0`** removes all full turns and excerpts while retaining the Git context. This also removes the last answer available to **`/copy`**. **`/clear keep 2`** retains up to two recent full turns and the context while removing excerpts.

The next request prioritizes your question, authorized sources and recent full turns. It includes older excerpts only when they fit. Compaction does not contact a provider or change which files you have approved. The savings refer to serialized chat history in UTF-8 bytes. They do not guarantee a particular reduction in billable tokens.

## Read the context window

**`/context-window`** reports usage. **`/context`** shows whether chat includes Git sources. **`/budget`** shows the local byte limit. Changing that limit or switching Git sources on or off starts a new chat. For a read-only preview, try **`/budget tokens Which tests cover empty orders?`**.

Use **`/context-window`** or **`/window`** to inspect the current in-memory snapshot before your next question. The local budget shows UTF-8 bytes used and remaining, with a breakdown for instructions, Git context, and chat history. The history count distinguishes full turns from excerpts. The next request can use fewer turns or different sources.

The history size in **`/cache`** counts the text of full turns and excerpts in memory. They share a limit of 1 MiB in UTF-8. **`/context-window`** also counts the JSON formatting and separators used to send that history.

The local token estimate is separate from the byte budget. The status bar estimates one token per four UTF-8 bytes. The detailed panel uses a cached tokenizer when available and labels its counting method. Provider tokenization can differ. The estimated space excludes provider overhead and the next response. Last reported input comes from the previous response when available.

For example, these lines come from a new session with the default budget, before loading a model catalog.

```text
Local budget: 1,654 / 32,000 UTF-8 bytes (5%)
Remaining: 30,346 bytes
Chat history: 0 bytes (0 full turns, 0 excerpts)
Local estimate: 414 tokens (bytes/4)
Model window: unknown
```

The instructions already use 1,654 bytes in this example. With no chat history, **`/compact`** has nothing to shorten. After a few questions, try **`/compact preview`** and compare the history size with the space taken by Git sources.

For the Codex provider, use **`/models`** to load the model catalog for the session. The panel can then show the selected model's window and maximum window when the catalog provides them. The catalog may be cached and some limits are unknown. Use **`/budget tokens TEXT`** to preview a question with a local token estimate, or **`/compact preview`** to check potential history savings.

## Choose a Codex model

Run **`/provider`** to see which client handles chat and whether it supports formal reviews. This check is local. Codex supports chat and patch requests. ANACONDA stops a formal **`/audit`** before sending because the current Codex output cannot verify model identity. Claude Code supports formal reviews when the response confirms the requested model and passes the review checks. See **`/help audit`** for details.

Switch clients with **`/provider codex`** or **`/provider claude-code`**. Changing providers starts a new chat. The interactive terminal recalls your confirmed model, effort and skill for each provider in the current local profile. If you have never selected a model for a provider, it starts with its default. When you switch back, the terminal restores the choices you were using in this session.

Startup options such as **`--model`**, **`--effort`** and **`--skill`** override individual choices for this session. If you specify the saved model, its saved effort still applies unless you override it. When **`/resume`** changes the model, the saved effort applies only if it matches the checkpoint's provider and model. Startup options and one-shot commands leave saved choices unchanged.

Use **`/login sign-in`** to sign in to ChatGPT through Codex. In a remote terminal, use **`/login device`**. Run **`/models`** to list models and reasoning levels for that login. This list can be cached. Seeing an entry does not guarantee access to the model.

Use **`/effort`** to choose both settings. Effort controls how much reasoning the model uses. Higher levels may take longer and consume more tokens.

1. Use **↑** and **↓** to move from your current selection, marked **`*`**. You can also type a number or complete a name with **Tab**. Compare the default reasoning level and the context window in tokens, when reported. A separate maximum may require a different configuration. Press **Enter** to view the levels for that model.
2. Read the short examples for the available levels. Choose one by number or name and press **Enter**. Use **Backspace** on an empty prompt or type **`back`** to revisit the models. **Esc** or an empty line cancels the entire selection.

To jump to the levels for one model, type **`/effort gpt-6.3-astra`** or **`/effort 2`**. To choose both at once, type **`/effort 2 high`** or **`2 high`** at the model step. The console loads the catalog if needed and checks the combination before saving. Numbers refer to the order in the current catalog. Use the ID if you want a specific model across sessions.

At the model step of **`/effort`** or **`/models`**, you can also enter both numbers together. For example, **`2 3`** chooses the second model and the third option in its level list. The list starts with **`1`** for **`auto`**, and the remaining options depend on the model. Check the preview before pressing **Enter**. Outside the menu, use the level name as in **`/effort 2 high`**.

In the model menu, type a number and a space to browse just that model’s levels with **↑** and **↓**. Type **`2 hig`** to preview **`high`** when available. **Enter** confirms a unique match. If several levels match, **Tab** cycles through them. **Esc** leaves both settings unchanged.

Changing the model starts a new chat after confirmation. **`/effort high`** changes only the level and keeps the chat. This shortcut uses the current list if available. Otherwise, Codex checks support before sending the next request. **`/effort auto`** lets Codex use its own settings. The menu shows the catalog default for reference.

If sign-in fails, the prompt and model list mark the level as **pending**. Check **`/provider`** to see which level your next question or patch request will use. You can finish signing in through the Codex CLI and continue in the same console. The pending level becomes active when Codex replies. Cancelling or retrying keeps your choice, and an explicit model or effort selection takes precedence.

Inside a menu, **Tab** completes the visible options. It also completes **`model 2 h`** or **`effort 2 h`** using the levels listed for that model. For a custom model ID, use **`/model`** with the slash or choose its list number. Start with **`/`** to complete a different command.

In a terminal, **`anaconda effort`** opens the model list. **`anaconda effort 2`** opens the levels for the second model. To start a chat with both settings already chosen, use **`anaconda --console --model gpt-6.3-astra --effort high`**. Redirect the output or add **`--format text`** to read the choices without opening a chat. In the chat, shortcuts such as **`effort high`** and **`effort 2 high`** also work without the slash.

To change only the model, open **`/models`**, type its number and press **Enter**. Use **`/model 1`** later to select the first entry from the latest list. In chat, **`model 1`** and **`model 1 high`** also work without the slash. If the catalog is empty or your ID is missing, check **`/login`**, refresh **`/models`** or use **`/model ID`** with a known identifier.

**`/model gpt-6.3-astra persistent`** requests the `persistent` reasoning level. ANACONDA accepts it only for that exact model and checks the Codex catalog before sending. It can use more tokens and run for up to 24 hours. Press Ctrl+C to cancel. **`/help effort`** explains each level without checking your account. On a small screen, it shows a short comparison. Use **`/help effort all`** for the full descriptions and examples.

The official Codex CLI manages your sign-in. Use your own account and keep credentials out of the chat. ANACONDA passes the selected level to Codex as `model_reasoning_effort`. A request for persistent reasoning does not save your chat between sessions or grant permission to apply code. See OpenAI's [long-running work guide](https://learn.chatgpt.com/docs/long-running-work) and [Codex configuration reference](https://learn.chatgpt.com/docs/config-file/config-reference).

## Work with a repository

The tutorial also offers these actions for authorized source code.

- **`/analyze`** inspects committed source files locally.
- **`/forensics --language=Rust`** limits local source analysis to Rust.
- **`/search defs:total`** finds declarations named `total` in the current scope.
- **`/create --preview shop`** lists the files of a new Python project without writing them.
- **`/implement --preview TEXT`** previews a patch request locally. Replace `TEXT` with your task.
- **`/patches PATCH_ID`** shows the proposed changes and any recorded test results.
- **`/test PATCH_ID`** runs a reviewed patch in a disposable copy. Replace `PATCH_ID` with its identifier.

Use **`/help forensics`** for Java and Rust examples. Static inspection reads committed source files without running the project. It excludes compiled binaries. Language support varies between text inspection and structured parsing. Install the optional parsers with `python -m pip install ".[forensics]"` from the ANACONDA checkout in your virtual environment.

### Find a project and request a change

After you confirm a patch request, **Current code** shows an excerpt from the selected source when available. **Draft** shows the proposed changes as code arrives. Some providers return complete blocks only near the end. The preview is temporary and can change before validation. The final diff shows the path, addition and removal totals, and old and new line numbers. Review the proposal before **`/test`** or **`/apply`**.

For chat answers, **Draft code** shows recent lines, the block number and the language when recognized. A draft can change or disappear before the answer arrives. Check the numbers in the completed answer. **`/copy 2`** or **`/copy #2`** copies its second block. Use **`/copy 2 example.py`** to save that block to a new file. See **`/help copy all`** for more examples. In a diff, **`+`** marks additions and **`-`** marks removals. Private turns and redirected output skip live previews.

You can describe an edit directly in English or Portuguese. Use a project you are authorized to inspect. Each line below is a separate example for the console.

| What to type | What happens |
| --- | --- |
| **`List local repositories`** | List nearby Git checkouts. Type a number and press Enter to select one, or press Enter alone to cancel. |
| **`Find files related to cart in the shop repository`** | Look for matching files and tests locally. |
| **`Where is total defined?`** | Look for the declaration and show its file and line. |
| **`Find count_items`** | Look for an identifier in the code. Use backticks for a plain name, as in **`` Find `total` ``**. |
| **`Find files containing checkout`** | Search committed text for the word `checkout`. |
| **`Read src/cart.py`** | Display a page of committed source. Use **`/more`** to continue or **`/read src/cart.py:42`** to jump to line 42. |
| **`Preview a fix for src/cart.py`** | Show the proposed request and token estimate locally in the selected project. |
| **`Fix the total in src/cart.py`** | Prepare the focused request and ask before contacting the model. |
| **`/ask How does cart.py calculate the total?`** | Use ordinary chat with the current chat context settings. |

When you start at home, discovery checks common development folders such as `Projects`, `repos`, `src` and `source/repos`. It checks one level of children using Git markers. An ANACONDA request also checks the package files and the checkout containing the running installation. A similarly named folder alone is insufficient. For a project elsewhere, use **`/repo PATH`**.

The console shows up to 50 choices at once. Numbers refer to the list you just saw. Choosing a different project by number leaves chat sources off.

If you start outside Git, a successful search, read or local preview remembers the checkout for follow-up requests, **`/index`**, **`/search`**, **`/read`**, **`/more`** and **`/implement`**. Try **`/scope src`** to focus on one directory or **`/scope .`** to return to the root when permitted. This temporary scope also limits patch requests and previews. It leaves your chat history and chat sources unchanged.

Use **`/clear`** to forget a temporary checkout and its scope. Use **`/repo PATH`** to select a checkout for all repository commands and **`/context`** to check chat sources. When a patch passes validation, ANACONDA selects its checkout so **`/test`** and **`/apply`** refer to the right project.

ANACONDA uses the selected scope and repository policy. It reads the committed version at `HEAD`, ignoring uncommitted edits. Explicit paths take priority. Otherwise it compares filenames and can search for declarations or text. A numbered prompt lets you resolve ambiguous matches. Quote paths that contain spaces, as in **`Read "src/line items.py"`**.

For a definition or a single word in file contents, the search tries likely modules first and continues in batches until it finds a match or reaches a limit. Each batch fits 32 files and 96 KiB. The search starts at most 32 batches and stops starting new ones after 30 seconds. The terminal reports how many files it searched and whether privacy checks withheld files. Partial results can omit other matches. Use **`/scope PATH`** in a selected project to narrow the search, or use **`/implement --preview --target=PATH TEXT`** to specify a target.

For example, **`Improve the design and documentation of model selection in the Anaconda repository`** can select `anaconda_harness/model_ui.py`, `docs/skills.md` and the existing `tests/test_model_selection.py` test plan. You can also target a tracked `README.md` or a Markdown file under `docs/` explicitly. Documentation stays outside the default source inventory.

Before sending, check the files listed as targets, any read-only signatures, the planned tests and the requested model and effort. The request contains the task and selected source context. It leaves out the chat history. Type **`yes`** to request a diff or press Enter to cancel. A validated diff has passed local checks on its format and scope. Its code has not run. Review the diff before **`/test PATCH_ID`** or **`/apply PATCH_ID`**. Both commands require their own review confirmation.

Use **`/help implement`** to see the workflow and **`/help patches all`** for examples. **`/patches PATCH_ID`** shows the recorded diff and any saved test results without running code. A **VALIDATED** proposal can still be awaiting its first test run. For code with a saved plan, **`/apply PATCH_ID`** runs the tests again even if **`/test PATCH_ID`** already passed. Document-only changes skip tests. If an older proposal has no saved test plan, **`/test`** declines to run and **`/apply`** warns you before proceeding without tests.

In a noninteractive shell, a plain edit request such as `anaconda "Fix src/cart.py"` produces a local preview, even with `--authorized`. Use the explicit `anaconda implement` command for scripted submissions. Use `anaconda --prompt "TEXT"` to force a question.

RSI measures changes to context selection in a separate evaluation. Mentioning RSI alongside a concrete software change prepares that change for review. It does not start a cycle. See [Preview a change to ANACONDA](#preview-a-change-to-anaconda) for the dedicated command.

### Inspect a source repository

In a trusted workspace, select a Git repository you have permission to read. Replace the example path, folder and symbol with ones from your project.

1. **`/repo C:\projects\shop`** --- Select the local repository.
2. **`/scope src`** --- Limit inspection to the source directory.
3. **`/index --language=Java,Rust`** --- List matching files at the current commit.
4. **`/forensics --language=Java,Rust`** --- Record a local analysis of those languages.
5. **`/search defs:total`** --- Find declarations in the current scope. Add the same language filter to restrict the search.
6. **`/integrity`** --- Verify that the recorded evidence matches its seal.

To revisit an analysis, use **`/history`** and copy its ID into **`/report AUDIT_ID`** or **`/integrity AUDIT_ID`**. From the shell, use **`anaconda history`** and **`anaconda report AUDIT_ID`** in the same repository and profile. Use **`/help history`** for a reminder.

For a large selection, add **`--batch=1`** to the index command. Use the reported batch count to inspect the other batches. Keep the same language filter and batch number across **`/index`**, **`/forensics`** and **`/search`** when comparing their results.

The catalog recognizes 125 filename patterns across 75 language labels. Some extensions have multiple meanings. Check the parser and coverage reported for each file. A text-only result can support a text search even when a declaration search finds nothing. An empty result alone cannot establish that a symbol is absent. The inspection excludes uncommitted edits and does not decompile binaries.

### Build and test a small application

Start in an existing directory where `shop` does not exist. Each line below is a separate console command.

1. **`/create --preview shop`** --- Inspect the planned files without writing them.
2. **`/create shop`** --- Create a Python package with a test, make its initial local Git commit and select the new repository.
3. **`/implement --preview --target=shop/app.py Return the sum of integer arguments`** --- Check the selected file and request size locally.
4. **`/implement --target=shop/app.py Return the sum of integer arguments`** --- Request a proposed change and tests. Review the destination and type `yes` to send the request.
5. **`/patches PATCH_ID`** --- Replace `PATCH_ID` with the proposal's ID and inspect the diff. Check both application and test code.
6. **`/test PATCH_ID`** --- Run reviewed tests in a disposable copy. Testing executes project code with your local permissions. Use a trusted test environment.
7. **`/apply PATCH_ID`** --- Repeat verification and apply the change to your working tree if it passes. This step leaves the changes uncommitted.

You can also type **`show the last patch`**, **`test the patch PATCH_ID`** or **`apply the patch PATCH_ID`**. When prompted to test or apply a patch in the console, type `yes` and then the exact short patch ID. If the first eight digits match more than one proposal, the console asks for the full ID including `patch_`. Press Enter at either prompt to cancel. Use **`/discard PATCH_ID`** to discard a validated proposal. Use **`/help implement`** for examples, including how to preview a repair after a failed test.

### Preview a change to ANACONDA

From the root of the ANACONDA checkout, run this command in your shell.

```shell
anaconda rsi cycle --preview --repo . --scope anaconda_harness --target anaconda_harness/retrieval.py --provider codex
```

The preview shows the selected sources, model and estimated request size. It uses the current commit. It makes no model request, runs no tests and writes no patch. A real evaluation cycle requires a separate sealed development set and explicit approval. An accepted proposal still needs a human review before application.

For an editable example, run `anaconda rsi init --dev-set ../dev --repo .` from the checkout. Choose a new directory. Edit the cases and run `anaconda rsi check-cases --dev-set ../dev` to validate the metadata, source files and line numbers. Neither command uses a provider.

To prepare the development set outside the checkout, run `anaconda rsi seal --dev-set ../dev --repo .`. Check it with `anaconda rsi verify --dev-set ../dev --repo . --format json`. Pass its `manifest_sha256` as `--manifest-sha256` along with `--dev-set ../dev` to require that same set in the preview or the real cycle. Add `--check-cases` to validate A/B cases before opening the profile.

Use `anaconda rsi verify --dev-set ../dev --changes` to count additions, modifications and removals before replacing the manifest. File names stay private.

Run `anaconda rsi baseline --repo . --dev-set ../dev --check-cases --deadline 300 --format json` to measure a trusted commit without a provider or journal. Review the commit, manifest and isolation notice, then type the exact `MEDIR` phrase shown. This runs project code in a disposable worktree. On Windows and macOS the code can still access the network and local files. The prompt goes to stderr and the JSON report on stdout includes the aggregate metrics and the digests of the manifest, evaluator and reference results.

Add `--format json` to the preview to inspect how many cycles fit the estimated token and cost budget. Use `anaconda rsi status --runs` to find a run or `anaconda rsi status --run latest` to see the latest recorded decisions and usage. Use `anaconda rsi status --compare FROM TO` with two run or cycle entry numbers to measure changes on the same evaluation set. Use the same `--ledger-dir` throughout. See the [RSI operator guide](auto-rsi.md) for historical runs and journal checkpoints.

Add `--preserve-complete` to both the preview and the cycle to reject a proposal that loses any previously complete case. In `rsi status --run latest --format json`, `case_changes` shows how many cases became complete, lost coverage, started failing or recovered. These counts compare each measured candidate with its own baseline and keep individual case IDs private.

Use `--no-new-failures` with `cycle` or `evaluate-diff` to reject a new case error even when another case recovers. The preview and run summary show `no_new_failures` when enabled. You can combine it with `--preserve-complete`.

Add `--require-red-green` to require a new pytest file under `tests/`. After you approve the diff, at least one new test must fail during its test call on the baseline. Every required case must run and the suite must pass on the candidate with the same case IDs and parameters. Collection errors and skipped required cases invalidate the proof. Check `require_red_green` in the preview or in `rsi status --run latest --format json`.

Use `anaconda rsi status --run latest --attempts --format json` to include interrupted attempts. The `run.attempts` section lists current patch states and recorded usage. A missing `cycle_seq` means there is no unique matching cycle. The run totals still come from its final journal entry.

To review a local change without a provider, run `anaconda rsi evaluate-diff --preview --repo . --scope anaconda_harness --target anaconda_harness/retrieval.py --diff-file ../candidate.diff --dev-set ../dev --format json`. Use a UTF-8 Git diff up to 256 KiB. Pin the preview with `--expected-commit`, `--diff-sha256` and `--manifest-sha256`. Remove `--preview` to review the diff and confirm the exact `EXECUTAR` phrase before the baseline, tests and candidate run. The JSON report goes to stdout and the diff review goes to stderr. A validated patch remains pending review in the same profile.

Use **`anaconda rsi cycle --help`** to see the options. For session commands, **`anaconda search --help`** displays the same explanation as **`/help search`**.
