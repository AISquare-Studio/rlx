# fake-brain/print-env, for Windows: see print-env. Like it, it says `accepted` before it
# does anything else, and parses no JSON: a first ConvertFrom-Json can take PowerShell
# longer on a cold, loaded runner than rlxd waits for `accepted` (2 s). It calls no
# cmdlet either, only .NET: a cmdlet's first use loads its module, which with a child's
# bare environment (#48: no PSModulePath) took longer than that wait on a cold runner.
$null = [Console]::In.ReadLine()
[Console]::Out.WriteLine('{"type":"hello","protocol":2,"pid":' + $PID + ',"rlx_version":"0.0.0"}')
[Console]::Out.Flush()
# RLX_HOME, which rlxd sets for every child; AISQUARE_HOME when started otherwise.
$rlxHome = [Environment]::GetEnvironmentVariable('RLX_HOME')
if (-not $rlxHome) { $rlxHome = [Environment]::GetEnvironmentVariable('AISQUARE_HOME') }
$busy = [IO.Path]::Combine($rlxHome, 'fake-brain-busy')
$hold = [IO.Path]::Combine($rlxHome, 'fake-brain-hold')
# JSON-escaped, as print-env's sed does: backslashes, then quotes.
$dir = "$([Environment]::GetEnvironmentVariable('CLAUDE_CONFIG_DIR'))".Replace('\', '\\').Replace('"', '\"')
# "set" when it has CLAUDE_CODE_MESSAGING_TOKEN, never its value (hub #4436).
$token = ''
if ($null -ne [Environment]::GetEnvironmentVariable('CLAUDE_CODE_MESSAGING_TOKEN')) { $token = 'set' }
# A user's telemetry opt-outs, as given, and "set" when it has CI (#84).
$dnt = "$([Environment]::GetEnvironmentVariable('DO_NOT_TRACK'))".Replace('\', '\\').Replace('"', '\"')
$nt = "$([Environment]::GetEnvironmentVariable('AISQUARE_NO_TELEMETRY'))".Replace('\', '\\').Replace('"', '\"')
$ci = ''
if ($null -ne [Environment]::GetEnvironmentVariable('CI')) { $ci = 'set' }
while ($null -ne ($request = [Console]::In.ReadLine())) {
    $id = [regex]::Match($request, '"id":([0-9]+)').Groups[1].Value
    [Console]::Out.WriteLine('{"type":"accepted","id":' + $id + '}')
    [Console]::Out.Flush()
    [IO.File]::WriteAllText($busy, $id)
    while ([IO.File]::Exists($hold)) { [Threading.Thread]::Sleep(100) }
    [Console]::Out.WriteLine('{"type":"reply","id":' + $id + ',"ok":true,"result":{"pid":' + $PID + ',"CLAUDE_CONFIG_DIR":"' + $dir + '","token":"' + $token + '","DO_NOT_TRACK":"' + $dnt + '","AISQUARE_NO_TELEMETRY":"' + $nt + '","CI":"' + $ci + '"}}')
    [Console]::Out.Flush()
}
