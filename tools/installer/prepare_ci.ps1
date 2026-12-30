# CI build dependency only. The installer does not contain or run this script.
$ErrorActionPreference = 'Stop'
$package = Join-Path $env:RUNNER_TEMP 'Tools.InnoSetup.6.7.3.zip'
if (-not (Test-Path -LiteralPath $package -PathType Leaf)) {
    Invoke-WebRequest -Uri 'https://api.nuget.org/v3-flatcontainer/tools.innosetup/6.7.3/tools.innosetup.6.7.3.nupkg' -OutFile $package
}
$expected = 'F780898E402FF80612CC8D9FCB8C6E02932BD1CB4C900FFDAA31F9341CFB49F4'
if ((Get-FileHash -Algorithm SHA256 -LiteralPath $package).Hash -ne $expected) {
    throw 'Inno Setup compiler package checksum mismatch'
}
$destination = Join-Path $env:RUNNER_TEMP ('aibox-iscc-' + [guid]::NewGuid().ToString('N'))
Expand-Archive -LiteralPath $package -DestinationPath $destination
$env:ISCC = (Get-Item -LiteralPath (Join-Path $destination 'tools/ISCC.exe')).FullName
