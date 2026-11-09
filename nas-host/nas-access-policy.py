#!/usr/bin/env python3
"""Keep NAS sharing and proxy control ports on the LAN and Tailscale."""
from pathlib import Path
import ipaddress, json, subprocess

marker = Path('/etc/nas-recovery/access-policy.json')
name = 'nas_recovery_access'
existing = subprocess.run(['nft', 'list', 'table', 'inet', name], capture_output=True).returncode == 0
if existing and not marker.exists():
    raise SystemExit('Refusing to replace an unrecognized firewall table')
networks = set()
for interface in json.loads(subprocess.check_output(['ip', '-j', 'address'])):
    addresses = interface.get('addr_info', [])
    if any(a.get('local') == '192.168.31.201' for a in addresses):
        for address in addresses:
            if address.get('family') == 'inet6' and address.get('scope') == 'global':
                networks.add(str(ipaddress.ip_network(
                    address['local'] + '/' + str(address['prefixlen']), strict=False)))
rules = ['ct state established,related accept', 'iifname "lo" accept',
         'iifname "tailscale0" accept', 'iifname "docker0" accept',
         'iifname "br-*" accept', 'ip saddr 192.168.31.0/24 accept']
if networks:
    rules.append('ip6 saddr { ' + ', '.join(sorted(networks)) + ' } accept')
rules += ['tcp dport { 53,111,139,445,2049,20048,5005,5006,5335,7890,7891,7893,8200,9876,9999,19798,28081,28991 } drop',
          'udp dport { 53,111,137,138,2049,20048,5335,7893,9999 } drop']
config = ('delete table inet ' + name + '\n' if existing else '')
config += 'table inet ' + name + ' {\n chain inbound {\n type filter hook input priority -5; policy accept;\n'
config += '\n'.join('  ' + rule for rule in rules) + '\n }\n}\n'
subprocess.run(['nft', '-c', '-f', '-'], input=config, text=True, check=True)
subprocess.run(['nft', '-f', '-'], input=config, text=True, check=True)
marker.write_text(json.dumps({'owner': 'nas-recovery-20261108', 'lan_ipv6': sorted(networks)}))
marker.chmod(0o600)
