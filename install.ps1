# AnnaTeach for Windows: installs the latest version, or updates to it. Data is never touched.
# irm https://raw.githubusercontent.com/stapsgs/annateach/main/install.ps1 | iex
& {
  $ErrorActionPreference = 'Stop'
  $ProgressPreference = 'SilentlyContinue'
  [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
  $base = if ($env:ANNATEACH_BASE -eq 'http://127.0.0.1:8123') { $env:ANNATEACH_BASE } else { 'https://github.com/stapsgs/annateach/releases/latest/download' }
  $name = 'AnnaTeach-windows.zip'
  $app = Join-Path $env:LOCALAPPDATA 'Programs\AnnaTeach'
  $exe = Join-Path $app 'AnnaTeach.exe'
  $old = "$app.previous"
  $tmp = Join-Path $env:TEMP ('annateach-' + [guid]::NewGuid())
  New-Item -ItemType Directory $tmp | Out-Null
  try {
    Write-Host 'Скачиваю AnnaTeach...'
    Invoke-WebRequest "$base/$name" -OutFile "$tmp\$name" -UseBasicParsing
    Invoke-WebRequest "$base/SHA256SUMS.txt" -OutFile "$tmp\sums.txt" -UseBasicParsing
    Write-Host 'Проверяю...'
    $want = (Get-Content "$tmp\sums.txt" | Where-Object { $_ -match [regex]::Escape($name) + '$' }) -split '\s+' | Select-Object -First 1
    if (-not $want -or (Get-FileHash "$tmp\$name" -Algorithm SHA256).Hash -ne $want) { throw 'Файл скачался с ошибкой. Запустите команду ещё раз.' }
    Expand-Archive "$tmp\$name" "$tmp\new"
    $test = Start-Process "$tmp\new\AnnaTeach\AnnaTeach.exe" '--self-test' -Wait -PassThru
    if ($test.ExitCode -ne 0) { throw 'Эта версия не запускается на вашем компьютере. Ничего не изменено.' }
    $running = { Get-Process AnnaTeach -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe } }
    if (& $running) {
      Write-Host 'Сохраните работу и закройте AnnaTeach. Жду...'
      while (& $running) { Start-Sleep 1 }
      Start-Sleep 1
    }
    New-Item -ItemType Directory (Split-Path $app) -Force | Out-Null
    if (Test-Path $app) {               # the old version is kept beside the new one
      if (Test-Path $old) { Remove-Item $old -Recurse -Force }
      Move-Item $app $old
    }
    try { Copy-Item "$tmp\new\AnnaTeach" $app -Recurse }
    catch {
      Remove-Item $app -Recurse -Force -ErrorAction SilentlyContinue
      if (Test-Path $old) { Copy-Item $old $app -Recurse }
      throw
    }
    try {
    $shell = New-Object -ComObject WScript.Shell
    foreach ($place in 'Desktop', 'Programs') {
      $link = $shell.CreateShortcut((Join-Path ([Environment]::GetFolderPath($place)) 'AnnaTeach.lnk'))
      $link.TargetPath = $exe
      $link.WorkingDirectory = $app
      $link.Save()
    }
    } catch { Write-Host "Значок создать не удалось. Программа здесь: $exe" }
    Write-Host "Готово: $app"
    if (-not $env:ANNATEACH_NO_START) { Start-Process $exe }
  } finally { Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue }
}
