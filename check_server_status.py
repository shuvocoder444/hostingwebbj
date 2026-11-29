"""Opt-in SSH connectivity check. This file does not connect when imported."""
import argparse
import getpass
import os

import paramiko


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('host', help='SSH hostname or IP address')
    parser.add_argument('--user', required=True, help='SSH username')
    parser.add_argument('--key', default=os.getenv('SSH_KEY_PATH'), help='Private key path (or SSH_KEY_PATH)')
    parser.add_argument('--port', type=int, default=22)
    args = parser.parse_args()

    if not args.key:
        parser.error('Pass --key or set SSH_KEY_PATH.')

    passphrase = os.getenv('SSH_KEY_PASSPHRASE')
    if passphrase is None:
        passphrase = getpass.getpass('SSH key passphrase (leave blank if none): ')

    client = paramiko.SSHClient()
    client.load_system_host_keys()
    try:
        client.connect(
            hostname=args.host,
            port=args.port,
            username=args.user,
            key_filename=args.key,
            passphrase=passphrase or None,
            timeout=15,
            banner_timeout=15,
        )
        _, stdout, _ = client.exec_command('printf SSH connection successful')
        print(stdout.read().decode('utf-8', errors='replace'))
    finally:
        client.close()


if __name__ == '__main__':
    main()
