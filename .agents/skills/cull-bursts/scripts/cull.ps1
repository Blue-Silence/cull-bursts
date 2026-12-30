# Run from the original working directory. Resolve the skill junction before walking up.
$ErrorActionPreference = 'Stop'
$skill = Get-Item -LiteralPath (Split-Path -Parent $PSScriptRoot) -Force
if ($skill.Attributes -band [IO.FileAttributes]::ReparsePoint) {
    if ($skill.PSObject.Methods['ResolveLinkTarget']) {
        $skill = $skill.ResolveLinkTarget($true)
    } else {
        # Windows PowerShell 5.1
        $target = @($skill.Target)[0]
        if (!$target) { throw "Cannot resolve skill link: $skill" }
        if (![IO.Path]::IsPathRooted($target)) { $target = Join-Path $skill.Parent.FullName $target }
        $skill = Get-Item -LiteralPath $target -Force
    }
}
$repo = $skill.Parent.Parent.Parent.FullName
$python = Join-Path $repo '.venv\Scripts\python.exe'
$sam = Join-Path (Split-Path -Parent $repo) '.venv-sam31\Scripts\python.exe'
$weights = Join-Path $repo 'models\sam3.1_multiplex.pt'
$spec = Join-Path $repo 'spec'
$workflow = Join-Path $repo 'tools\workflow.py'
foreach ($path in @($workflow, $python, (Join-Path $repo 'ai_culling\workflow.py'),
                    (Join-Path $spec 'README.md'), (Join-Path $spec 'general.md'))) {
    if (!(Test-Path -LiteralPath $path -PathType Leaf)) { throw "Missing or inaccessible: $path" }
}
if (!$args.Count -or $args[0] -eq 'paths') {
    [pscustomobject]@{
        Repo = $repo
        Python = $python
        Workflow = $workflow
        Spec = $spec
        SamPython = $sam
        Checkpoint = $weights
        SamFilesPresent = (Test-Path -LiteralPath $sam -PathType Leaf) -and (Test-Path -LiteralPath $weights -PathType Leaf)
    }
    return
}
$toolArgs = $args
if ($args[0] -eq 'sam') {
    if (!(Test-Path -LiteralPath $sam -PathType Leaf)) { throw "Missing SAM interpreter: $sam" }
    $python = $sam
    $toolArgs = @($args | Select-Object -Skip 1)
}
if (!$toolArgs.Count -or $toolArgs[0] -cnotmatch '^[a-z][a-z0-9_]*$' -or
    !(Test-Path -LiteralPath (Join-Path $repo "tools\$($toolArgs[0]).py") -PathType Leaf)) {
    throw 'Expected a tool name, e.g. workflow --help'
}
# -I prevents modules in the photo directory or PYTHONPATH from shadowing project code.
# -B keeps the read-only project usable in other workspaces. User paths stay caller-relative.
$entry = "import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); runpy.run_module('tools.'+sys.argv.pop(1),run_name='__main__',alter_sys=True)"
& $python -I -B -X utf8 -c $entry $repo @toolArgs
exit $LASTEXITCODE
