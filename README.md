Install link: https://discord.com/oauth2/authorize?client_id=1502479609701203998
Instructions are in the description of the discord bot

Here is a  dump of generic instructions for getting it working on a windows server:

#Machine Setup

open ports 3389 and 2 (below):
az network nsg rule create --resource-group RokVM3_group --nsg-name RoKVM3-nsg --name allow-ssh-myip --priority 910 --direction Inbound --access Allow --protocol Tcp --source-address-prefixes 149.13.197.43/32 --destination-port-ranges 22

Set-ExecutionPolicy Bypass -Scope Process -Force; [System.Net.ServicePointManager]::SecurityProtocol = [System.Net.SecurityProtocolType]::Tls12; Invoke-Expression ((New-Object System.Net.WebClient).DownloadString('https://community.chocolatey.org/install.ps1'))

$env:Path = [System.Environment]::GetEnvironmentVariable("Path","Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path","User")

choco install python312 -ysshd

$env:Path = [System.Environment]::GetEnvironmentVariable("Path","Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path","User")


Add-WindowsCapability -Online -Name OpenSSH.Server~~~~0.0.1.0
Start-Service sshd
^ if that fails, do these:
New-Item -ItemType Directory -Path C:\OpenSSH -Force | Out-Null

$asset = $release.assets | Where-Object { $_.name -eq "OpenSSH-Win64-v10.4.0.0.msi" }

$installer = "C:\OpenSSH\OpenSSH-Win64-v10.4.0.0.msi"

Invoke-WebRequest -Uri $asset.browser_download_url -OutFile $installer

Get-Item $installer

Start-Process msiexec.exe -ArgumentList "/i `"$installer`" ADDLOCAL=Server /qn" -Wait -PassThru

Get-Service sshd






######## on my PC -> ssh rokuser@20.118.132.121 (to accept fingerprint)
scp B:/Git/RoK/RoK.zip rokuser@20.118.132.121:C:/Users/rokuser/

######## back on the VM -> New-Item -Path "C:/Users/rokuser/RokBot" -ItemType Directory

Expand-Archive -Path RoK.zip -DestinationPath C:/Users/rokuser/RokBot
Move-Item -Path .\RoK -Destination ..\

#Bot setup

encode all py and txt files as UTF-8 if they're not already

python setup.py

run 'mitmproxy' on its own and then quit

check that there are cert files in ~/.mitmproxy/

scp B:/Git/RoK/mitmproxy-ca-cert.p12 rokuser@20.118.132.121:C:/Users/rokuser/

install it:
Import-PfxCertificate -FilePath "C:\Users\rokuser\RoK\mitmproxy-ca-cert.p12" -CertStoreLocation Cert:\CurrentUser\Root

set the proxy:
netsh winhttp set proxy 127.0.0.1:8080
"netsh winhttp show proxy" should say "Proxy Server(s) : 127.0.0.1:8080"

run:
python discordListener.py <discord bot auth token>

Manual bandit runs use `!bandit <region> <email> <password> [destination channel name]`.
Omit the destination to send the run's messages in the channel where the command
was issued. To send them elsewhere, add the destination channel name (or
`#channel-name`) after the password, for example:

`!bandit am2 player@example.com password bandit-results`

Configure saved alliance schedules with `!schedule`, then use `!schedule run`
and select an alliance to run its saved configuration immediately. This uses
the region, account, and channel settings stored for that alliance; the schedule
does not need to be enabled or due. Use `!schedule status`, `!schedule enable`,
and `!schedule disable` to manage saved schedules.

or run as a service if it keeps killing itself:
Install service worker:
Invoke-WebRequest -Uri "https://nssm.cc/release/nssm-2.24.zip" -OutFile "$env:USERPROFILE\Downloads\nssm.zip" -UseBasicParsing
  
  Expand-Archive "$env:USERPROFILE\Downloads\nssm.zip" -DestinationPath "$env:USERPROFILE\nssm"
  
  & "C:\Users\rokuser\nssm\nssm-2.24\win64\nssm.exe" install RoKBanditBot "C:\Users\rokuser\AppData\Local\Programs\Python\Python312\python.exe" "C:\Users\rokuser\RoK\discordListener.py ________________YOUR_DISCORD_BOT_TOKEN"
  
  > Set python path as C:\Python312\python.exe

New-Item -ItemType Directory -Path "C:\Users\rokuser\logs" -Force

  > Go to the I/O tab and set C:\Users\rokuser\RokBot\logs\stdout.log and C:\Users\rokuser\RokBot\logs\stderr.log as the log outputs
  
  > Go to the login tab, enable logging in as a user and put the server's remote user's name and password in
  
  > start the service with `net start RokBanditBot`
  > tail the service logs with Get-Content C:\Users\rokuser\logs\stderr.log -Wait
  > stop the service with `net stop RokBanditBot`
  > edit the service with `C:\Users\rokuser\Downloads\nssm\nssm-2.24\win64\nssm.exe edit RoKBanditBot`

make sure the service starts as rokuser with:
& "C:\Users\rokuser\nssm\nssm-2.24\win64\nssm.exe" set RoKBanditBot ObjectName ".\rokuser" "YOUR_WINDOWS_PASSWORD"
