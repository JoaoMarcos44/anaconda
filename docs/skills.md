# Skills and context guide

ANACONDA's skills are built-in review focuses. A focus adds guidance for your next questions and reviews. Open the tutorial with **`/skill`** or its alias **`/skills`** to see the active focus, available shortcuts, and useful actions. On a terminal with styling, the command appears in bold beside its explanation. In a plain terminal or pipe, the same text stays readable without formatting codes.

Choose a focus with **`/skill NAME`** or its shortcut from the table. Use **`/help NAME`** to read its full instruction without activating it. The active focus appears beside the model when space allows. You can always check it with **`/skill`** or **`/context-window`**.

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

1. Enter **`/help code-review`** to read the instruction and see a sample question. Each focus has its own example.
2. Enter **`/code-review`**, or **`/skill code-review`**, to select the focus.
3. Enter **`/ask Which tests should cover the empty input case?`** to send the question to the selected provider. Opening the tutorial and selecting the focus are local. If prompted, check the destination, model and selected sources. Type **`yes`** to approve or press Enter to cancel. Git source approval covers later questions with that selection. Use **`/context off`** to turn off Git sources and start a new chat.
4. Enter **`/skill off`** to return to general assistance and start a new chat.

For a one-time reference from your shell, run **`anaconda skill`**. A selection such as **`anaconda skill code-review`** applies only to that command. To begin an interactive session with the focus active, run **`anaconda --console --skill code-review`**. Scripts can use **`anaconda --skills --format json`** for the mapping from focus IDs to their instructions.

## Manage chat history

Use **`/compact [preview] [keep N]`** to shorten older turns locally. A turn is one question and its answer. The default is **`/compact keep 1`**, which keeps the latest full turn. Choose an integer from 0 to 8 to keep up to that many recent turns in full. Type **`/compact keep`**, add a space and press Tab to see what each value does.

**`/compact preview`** shows the potential savings without changing the chat. If you have only one turn, use **`/compact preview keep 0`** to see what shortening that turn would save. Use **`/compact preview keep 2`** to preview a longer history with the two most recent turns intact, then **`/compact keep 2`** to apply it.

Older turns become short excerpts. Long questions and answers keep their beginning and end, with a gap marked by `...`. Excerpts preserve indentation and spaces inside code. Details can be lost and the full turns cannot be recovered from the compacted history. ANACONDA keeps up to eight excerpts within a 4,096-byte serialized limit. It drops the oldest excerpts first. Compaction leaves Git sources unchanged. If there is nothing eligible or the result would not save space, the chat stays unchanged.

The local privacy check can block compaction when it detects potentially sensitive text in older turns or the resulting excerpts. If compaction is blocked, **`/clear`** discards the chat and cached context. In an interactive session, **`/clear keep 0`** removes all full turns and excerpts while retaining the Git context. **`/clear keep 2`** retains up to two recent full turns and the context while removing excerpts.

The next request prioritizes your question, authorized sources and recent full turns. It includes older excerpts only when they fit. Compaction does not contact a provider or change which files you have approved. The savings refer to serialized chat history in UTF-8 bytes. They do not guarantee a particular reduction in billable tokens.

## Read the context window

**`/context-window`** reports usage. **`/context`** shows whether chat includes Git sources. **`/budget`** shows the local byte limit. Changing that limit or switching Git sources on or off starts a new chat. For a read-only preview, try **`/budget tokens Which tests cover empty orders?`**.

Use **`/context-window`** or **`/window`** to inspect the current in-memory snapshot before your next question. The local budget shows UTF-8 bytes used and remaining, with a breakdown for instructions, Git context, and chat history. The history count distinguishes full turns from excerpts. The next request can use fewer turns or different sources.

The history size in **`/cache`** counts the text of full turns and excerpts in memory. **`/context-window`** also counts the JSON formatting and separators used to send that history.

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

Switch clients with **`/provider codex`** or **`/provider claude-code`**. Changing providers starts a new chat, restores the new provider's default model and clears your selected reasoning level. Your review focus stays active.

Use **`/login sign-in`** to sign in to ChatGPT through Codex. In a remote terminal, use **`/login device`**. Run **`/models`** to list models and reasoning levels for that login. This list can be cached. Seeing an entry does not guarantee access to the model.

Right after **`models`** or **`/models`**, type a number such as **`1`** and press **Enter**. The interactive toolbar previews the model before you confirm. If the number is outside the list, try another one. Press **Enter** on an empty line to cancel. Once you choose, cancel, or enter another command or question, numbers are chat messages again.

Use **`/model 1`** later in the session to select the first entry from the latest list, or **`/model ID`** to select an identifier. Changing the model starts a new chat. **`/effort`** shows the current reasoning level. Changing only the level preserves the chat.

**`/model gpt-6.3-astra persistent`** requests the `persistent` reasoning level. ANACONDA accepts it only for that exact model and checks the Codex catalog before sending. It can use more tokens and run for up to 24 hours. Press Ctrl+C to cancel. Use **`/effort auto`** to restore the Codex default. **`/help effort`** explains the options without checking your account.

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

When prompted to test or apply a patch in the console, type `yes` and then the exact short patch ID. Press Enter at either prompt to cancel. Use **`/discard PATCH_ID`** to discard a validated proposal. Use **`/help implement`** for examples, including how to preview a repair after a failed test.

### Preview a change to ANACONDA

From the root of the ANACONDA checkout, run this command in your shell.

```shell
anaconda rsi cycle --preview --repo . --scope anaconda_harness --target anaconda_harness/retrieval.py --provider codex
```

The preview shows the selected sources, model and estimated request size. It uses the current commit. It makes no model request, runs no tests and writes no patch. A real evaluation cycle requires a separate sealed development set and explicit approval. An accepted proposal still needs a human review before application.

Use **`anaconda rsi cycle --help`** to see the options. For session commands, **`anaconda search --help`** displays the same explanation as **`/help search`**.
