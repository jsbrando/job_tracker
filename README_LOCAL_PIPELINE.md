# Local pipeline

## Run it

1. Open PowerShell and run `cd E:\GitHub-Ava`.
2. Run `ollama serve` if Ollama is not already running.
3. Run `.\Run-DailyJobPipeline.ps1`.
4. Open the tracker URL printed at the end of the run.
5. Click **Refresh** and review the new jobs on the Active tab.
6. Open the cover-letter output folder and check the new `.docx` files.

## Flags and config

| Flag / setting | What it does |
|---|---|
| `-DryRun` | Scan and print results. Do not write jobs or letters. |
| `-SkipScan` | Skip the job scan. Generate cover letters only. |
| `-SkipCoverLetters` | Scan and ingest jobs. Skip cover letters. |
| `-MinBoardFit 65` | Add a scanned job only when Fit is 65% or higher. |
| `-MinFit 85` | Auto-generate cover letters only when Fit is 85% or higher. |
| `-InstallScheduledTask` | Register a weekday 6:30 AM scheduled task. |
| `"min_board_fit": 65` in `config/pipeline.json` | Default board cutoff. |
| `"min_fit": 85` in `config/pipeline.json` | Default cover-letter cutoff. |
| `"local_mode": true` in `config/pipeline.json` | **Generate CL** writes the letter on this PC. |
