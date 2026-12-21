# Copies the three skills into Claude's skill folder and records where this checkout is.
# Run it again after pulling a new version. It does not create or change any schedule.
$ErrorActionPreference = 'Stop'
$state = Join-Path $HOME '.axxess-daily'
$skills = Join-Path $HOME '.claude\skills'
New-Item -ItemType Directory -Force "$state\career\inbox", "$state\reports", $skills | Out-Null
foreach ($name in 'pr-and-findings', 'dependabot-alerts', 'career-radar') {
    New-Item -ItemType Directory -Force "$skills\$name" | Out-Null
    Copy-Item "$PSScriptRoot\skills\$name\SKILL.md" "$skills\$name\SKILL.md" -Force
}
Set-Content "$state\kit.txt" ($PSScriptRoot -replace '\\', '/')
if (-not (Test-Path "$state\config.json")) {
    Copy-Item "$PSScriptRoot\config.example.json" "$state\config.json"
    Write-Output "Edit $state\config.json before the first run."
}
Write-Output 'Installed pr-and-findings, dependabot-alerts and career-radar.'
