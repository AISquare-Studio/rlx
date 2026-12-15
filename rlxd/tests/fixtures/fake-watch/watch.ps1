# fake-watch/watch, for Windows: see watch.
$out = [Console]::Out
if ($args.Count -gt 0 -and $args[0] -eq 'brain') {
    $null = [Console]::In.ReadLine()
    $out.WriteLine('{"type":"hello","protocol":2,"pid":' + $PID + ',"rlx_version":"0.0.0"}')
    $out.Flush()
    while ($null -ne [Console]::In.ReadLine()) { }
    exit 0
}
$dir = if ($env:RLX_HOME) { $env:RLX_HOME } else { $env:AISQUARE_HOME }
Add-Content -Path (Join-Path $dir 'fake-watch.starts') -Value ("$PID $env:RLXD_WATCH_PARENT " + ($args -join ' '))
if (Test-Path (Join-Path $dir 'fake-watch-dies')) {
    [Console]::Error.WriteLine('fake-watch/watch: dying at start')
    exit 1
}
$protocol = 1
$named = Join-Path $dir 'fake-watch-protocol'
if (Test-Path $named) { $protocol = [int]((Get-Content $named -Raw).Trim()) }
$early = Join-Path $dir 'fake-watch.early'
if (Test-Path $early) {
    foreach ($said in [System.IO.File]::ReadAllLines($early)) { $out.WriteLine($said) }
}
$out.WriteLine('{"type":"hello","protocol":' + $protocol + ',"pid":' + $PID + ',"rlx_version":"0.0.0"}')
$out.Flush()
$queue = Join-Path $dir 'fake-watch.queue'
$saying = Join-Path $dir 'fake-watch.saying'
$heard = Join-Path $dir 'fake-watch.heard'
$reading = [Console]::In.ReadLineAsync()
while ($true) {
    if ($reading.Wait(50)) {
        $line = $reading.Result
        if ($null -eq $line) { break }
        Add-Content -Path $heard -Value $line
        $reading = [Console]::In.ReadLineAsync()
    }
    if (Test-Path $queue) {
        Move-Item -Path $queue -Destination $saying -Force
        foreach ($said in [System.IO.File]::ReadAllLines($saying)) { $out.WriteLine($said) }
        $out.Flush()
        Remove-Item -Path $saying -Force
    }
}
Add-Content -Path (Join-Path $dir 'fake-watch.order') -Value "ended $PID"
