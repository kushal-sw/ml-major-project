# PaperPulse in Python

PaperPulse summarizes research papers, finds the quoted line for each proposed claim, and helps a reviewer check whether the quote supports the claim and whether the references exist.

## Run it on your Mac

You need Python 3.9 or newer. The app uses the Python standard library and requires no pip packages.

1. Unzip the project.
2. Open Terminal in the PaperPulse-Python folder and run:

   ```sh
   python3 app.py
   ```

3. Open http://127.0.0.1:8765 in your browser, then click **Run sample**. Press Ctrl+C in Terminal to stop the server.

The sample is fictional. Approve the claim about quiz scores rising from 61% to 78%. Mark the claim about fewer real phishing clicks **Wrong** and record that its quote only discusses quiz scores. The invented 90% quote is flagged automatically. Look for the approved claim in Literature matrix and both problems in Flagged claims.

## Analyze a real paper

1. Copy `.env.example` to `.env` and set a server-side `LLM_API_KEY` and one or both model IDs, `LLM_FAST_MODEL` and `LLM_REASONING_MODEL`.
2. The default base is the OpenAI API. You can set `LLM_BASE_URL` to an HTTPS OpenAI-compatible provider supporting Chat Completions JSON object mode. Check that the chosen provider and model meet your course's free-tier requirement. Restart the app after changing `.env`.
3. Paste the text using page labels as shown below. Add the paper's reference-list pages for the citation audit. The app sends pasted text to the selected provider in live mode.
4. Use the same input with both models to compare their output and timings in Run history. Confirm cited works through a publisher or scholarly index and enter the verified link and grade in Citation audit.

```text
[Page 1]
Paste page one here.

[Page 2]
Paste page two here.
```

Review statuses and run history persist in the local SQLite file. CSV exports include run IDs and model names, including the clearly labeled synthetic sample. This app is a local classroom project.

## What each file does

| File | Purpose |
|---|---|
| app.py | Serves the website, records reviews in SQLite, and exports CSV |
| workflow.py | Validates inputs and model output, runs the prompt chain, and matches quotes |
| prompts.json | Existing prompt templates for study details, findings, and references |
| sample.json | Synthetic demonstration data |
| test_paperpulse.py | Tests the demo, review flow, export, and live workflow with a simulated provider |
| fixtures/validation-cases.csv | Original 30-case assignment dataset rerun against the Python quote checker |

Run the checks with `python3 -B -m unittest -v`. The fixture grades for evidence meaning are reviewer expectations. The automated fixture assertions cover quote location and exact text, including normalized spacing.

API documentation: https://developers.openai.com/api/docs/guides/structured-outputs?api-mode=chat
# ml-major-project
