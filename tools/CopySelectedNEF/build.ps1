# Build the standalone Windows Forms app with the .NET Framework compiler.
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$compiler = foreach ($framework in 'Framework64', 'Framework') {
    $path = Join-Path $env:WINDIR "Microsoft.NET\$framework\v4.0.30319\csc.exe"
    if (Test-Path -LiteralPath $path -PathType Leaf) {
        $path
        break
    }
}
if (-not $compiler) {
    throw 'Cannot find csc.exe. Install .NET Framework 4.8 on Windows and try again.'
}

$source = Join-Path $PSScriptRoot 'CopySelectedNEF.cs'
$exe = Join-Path $PSScriptRoot 'CopySelectedNEF.exe'
& $compiler /nologo /codepage:65001 /optimize+ /target:winexe "/out:$exe" $source
if ($LASTEXITCODE -ne 0) {
    throw "C# compilation failed with exit code $LASTEXITCODE."
}
Write-Output $exe
