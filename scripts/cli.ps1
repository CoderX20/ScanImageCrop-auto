$root = Split-Path $PSScriptRoot
& "$root\runtime\python\python.exe" -B -X utf8 -m scanimagecrop @args
exit $LASTEXITCODE
