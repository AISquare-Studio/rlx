# fake-brain/spawns-child, for Windows: see spawns-child. Before its hello it calls no
# cmdlet and starts no second PowerShell, only .NET and native programs, as print-env.ps1
# does (it says why a cmdlet's first use is slow). With Start-Process, Join-Path and
# Set-Content before its hello, it said none within rlxd's 30 s on a loaded windows-latest
# runner, and the brain rlxd started again said none within 10 s, with no other test of its
# suite running.
# Its child is cmd waiting on ping for five minutes, both native, both on NUL, as the POSIX
# script's sleep is: nothing but rlxd's stop ends them. Started by CreateProcess, not by the
# shell, and without CREATE_BREAKAWAY_FROM_JOB, they are in the brain's job.
$null = [Console]::In.ReadLine()
$system = [Environment]::SystemDirectory
$start = [Diagnostics.ProcessStartInfo]::new([IO.Path]::Combine($system, 'cmd.exe'))
$start.Arguments = '/d /c ' + [IO.Path]::Combine($system, 'PING.EXE') + ' -n 301 127.0.0.1 <nul >nul 2>&1'
$start.UseShellExecute = $false
$start.CreateNoWindow = $true
$child = [Diagnostics.Process]::Start($start)
# RLX_HOME, which rlxd sets for every child; AISQUARE_HOME when started otherwise.
$rlxHome = [Environment]::GetEnvironmentVariable('RLX_HOME')
if (-not $rlxHome) { $rlxHome = [Environment]::GetEnvironmentVariable('AISQUARE_HOME') }
[IO.File]::WriteAllText([IO.Path]::Combine($rlxHome, 'fake-brain-child.pid'), "$($child.Id)")
[Console]::Out.WriteLine('{"type":"hello","protocol":2,"pid":' + $PID + ',"rlx_version":"0.0.0"}')
[Console]::Out.Flush()
while ($null -ne [Console]::In.ReadLine()) { }
