$ErrorActionPreference = 'Continue'
$env:PYTHONUNBUFFERED = '1'
Set-Location 'E:\personel\superguy\DeepCollab'
$py = 'D:\soft\python 3.13.0\python.exe'
& $py -m pytest tests -q --tb=short --no-header 2>&1 | Out-File -FilePath 'E:\personel\superguy\DeepCollab\pytest_run.log' -Encoding utf8
Write-Output ("PYTEST_DONE exit=" + $LASTEXITCODE) | Out-File -FilePath 'E:\personel\superguy\DeepCollab\pytest_run.log' -Append -Encoding utf8
