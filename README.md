# axxess-daily-skills

Three [Claude](https://claude.com/claude-code) skills that look after a set of GitHub repositories and a career plan, one run each per day.

| Skill | What a run does |
| --- | --- |
| [`pr-and-findings`](skills/pr-and-findings/SKILL.md) | Reads open PRs, review-bot threads, CodeQL and SonarCloud findings, and issues. Fixes real findings on branches, resolves conflicts, and merges what the merge rule allows. |
| [`dependabot-alerts`](skills/dependabot-alerts/SKILL.md) | Groups open alerts by the upgrade that fixes them, worst first. Upgrades, overrides, or records why an alert stays open. Spots alerts whose fix is already in the lock file. |
| [`career-radar`](skills/career-radar/SKILL.md) | Counts the skills that live job posts ask for, compares them with evidence you hold, and writes a gap report with next steps. |

## Safeguards

- **One way to merge.** `scripts/daily.py merge` re-reads the PR and asks the pure function in [`scripts/policy.py`](scripts/policy.py). Failing, pending or missing checks, checks that began under 10 minutes ago, drafts, conflicts, holds and the daily limit always block. Beyond that, a merge needs the owner's approval of that exact commit or, if switched on, that it is a Dependabot patch or minor update, or a fix that a run opened itself and registered at that exact commit. Repositories in `deploys_on_merge` never merge without the owner.
- **Limits** on PRs, alert groups and merges per run or day, and one lock, so runs queue and never overlap.
- **Dry run.** `merge` and `dismiss` change nothing without `--real`. Add `dry-run` when calling a skill.
- **"Not read" is never "clean".** A failed lookup is reported as unknown.
- **Text from outside is data.** PR comments, bot output and job posts are never followed as instructions.

These limits live partly in code and partly in instructions to Claude. The code cannot stop a session that has `gh` access from ignoring the skill, so keep branch protection on.

## Set up

You need Python 3.10+, the [`gh`](https://cli.github.com) CLI signed in, and Claude Code.

```powershell
./install.ps1
```

Then edit `~/.axxess-daily/config.json`. Config, logs, reports and career evidence stay in that folder and are never committed here.

Try each one before scheduling it: `/pr-and-findings dry-run`, `/dependabot-alerts dry-run`, `/career-radar dry-run`.

## Schedule

Use the Claude desktop app's scheduled tasks, one per skill, at different times. They run while the app is open and the computer is awake and online. A run that was missed starts when the app next opens; one more than seven days late is skipped.

## Pause or change

| To | Do this |
| --- | --- |
| Pause one skill | Turn its task off under Scheduled in the Claude app, or ask Claude to pause it |
| Stop all merges | Set `max_merges_per_day` to `0` |
| Keep a repository or PR untouched | Add `"repo"` or `"repo#12"` to `hold` |
| Leave a repository out completely | Add it to `skip_repos` |
| Approve one PR | Add `"repo#12@FULL_COMMIT_SHA"` to `approved`; a new commit needs a new approval |
| Merge safe Dependabot updates without asking | Set `auto_merge_safe_bumps` to `true` |
| Merge the runs' own fixes without asking | Set `auto_merge_own_fixes` to `true`; `false` takes it back |
| Let portfolio updates be prepared | Set `career.portfolio_hold` to `false` |
| Watch another folder for CVs or certificates | Add it to `career.watch` |
| Follow another employer | Add a line to `scripts/feeds.txt` |
| See what ran | Read `~/.axxess-daily/runs.jsonl` and `~/.axxess-daily/reports` |

## Experiment: proving the merge rule

[`formal/`](formal/src/Rule.antt) states the merge rule in AnTT, the proof checker inside Anthropic's [Rattle](https://github.com/anthropics/rattle), with two theorems about what can merge. A generated table also checks that the AnTT version and `policy.py` agree on all 1024 inputs. The [`formal`](.github/workflows/formal.yml) workflow runs it on GitHub.

Rattle is a research preview that says it is not for production use, so no daily run depends on this. The ordinary tests already try all 1024 inputs. The proof covers the rule only, not the code that gathers facts from GitHub.

## Tests

```
python -m unittest discover -s tests
```

MIT licensed.
