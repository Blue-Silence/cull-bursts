# Windows PowerShell 5.1 / PowerShell 7. Does not copy files or replace an existing skill.
[CmdletBinding()]
param([string]$SkillsDirectory = (Join-Path $env:USERPROFILE '.agents\skills'))

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$source = Join-Path $repo '.agents\skills\cull-bursts'
$runner = 'scripts\cull.ps1'
$local = & (Join-Path $source $runner) paths
if ($local.Repo -ne $repo) { throw "Unexpected project root: $($local.Repo)" }
$dir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($SkillsDirectory)
$link = Join-Path $dir 'cull-bursts'
$roots = @($dir, (Join-Path $repo '.agents\skills'))
if (!$PSBoundParameters.ContainsKey('SkillsDirectory')) {
    $codexHome = if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $env:USERPROFILE '.codex' }
    $roots += Join-Path $codexHome 'skills'
}
foreach ($root in $roots) {
    if (!(Test-Path -LiteralPath $root -PathType Container)) { continue }
    foreach ($candidate in Get-ChildItem -LiteralPath $root -Directory -Force) {
        if ($candidate.FullName -in @($source, $link)) { continue }
        $md = Join-Path $candidate.FullName 'SKILL.md'
        if ((Test-Path -LiteralPath $md -PathType Leaf) -and
            (Select-String -LiteralPath $md -Encoding UTF8 -Quiet -Pattern '^name:\s*["'']?cull-bursts["'']?\s*$')) {
            throw "Another skill named cull-bursts exists: $md. No changes made."
        }
    }
}
if (!(Test-Path -LiteralPath $dir)) {
    [void][IO.Directory]::CreateDirectory($dir)
}
$existing = Get-ChildItem -LiteralPath $dir -Force | Where-Object { $_.Name -eq 'cull-bursts' }
if ($existing) {
    if ($existing.LinkType -notin @('Junction','SymbolicLink')) {
        throw "Refusing to replace $link. Expected a directory link."
    }
} else {
    New-Item -ItemType Junction -Path $link -Target $source | Out-Null
}
# Compare filesystem identity before executing anything through an existing link.
$identity = "import pathlib,sys; a,b=map(pathlib.Path,sys.argv[1:]); sys.exit(0 if a.samefile(b) else 1)"
& $local.Python -I -B -X utf8 -c $identity $link $source
if ($LASTEXITCODE -ne 0) { throw "Link does not point to $source. Left untouched: $link" }
$globalPaths = & (Join-Path $link $runner) paths
if ($globalPaths.Repo -ne $local.Repo) { throw "Project root mismatch: $($globalPaths.Repo)" }
Write-Output "Verified: $link -> $source"
