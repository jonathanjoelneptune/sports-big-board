# Exercise the actual updater and package in a private directory without publishing a release.
$ErrorActionPreference = 'Stop'
$root = Join-Path ([IO.Path]::GetTempPath()) ("PocketReplay-Test-" + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $root | Out-Null
try {
  $sdk = dotnet --version
  $compiler = Join-Path (Split-Path (Get-Command dotnet).Source) "sdk/$sdk/Roslyn/bincore/csc.dll"
  $framework = Join-Path ${env:ProgramFiles(x86)} 'Reference Assemblies/Microsoft/Framework/.NETFramework/v4.8'
  $references = 'mscorlib','System','System.Core','System.Web.Extensions','System.Net.Http','System.IO.Compression' |
    ForEach-Object { "/reference:$framework/$_.dll" }
  $runner = Join-Path $root 'UpdateTests.exe'
  dotnet $compiler /nologo /nostdlib+ /langversion:7.3 /platform:x64 "/out:$runner" @references Updates.cs tests/UpdateTests.cs
  if ($LASTEXITCODE) { throw 'Could not compile updater tests' }
  & $runner (Resolve-Path 'bin/Release/net48').Path $root
  if ($LASTEXITCODE) { throw 'Updater tests failed' }
} finally {
  Remove-Item -LiteralPath $root -Recurse -Force
}
