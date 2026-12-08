"""Expose the desktop bridge through stdio or loopback Streamable HTTP."""
import asyncio
import json
import os
from pathlib import Path
import runpy
import sys

HERE = Path(__file__).resolve().parent
RUNTIME = Path(os.environ.get('CODEX_DESKTOP_MCP_HOME', HERE / '.local')).resolve()


def main():
    os.environ['PYTHONUTF8'] = '1'
    os.environ['CODEX_DESKTOP_MCP_HOME'] = str(RUNTIME)
    role = sys.argv[1] if len(sys.argv) > 1 else 'stdio'
    if role == 'stdio':
        from desktop_bridge import main as desktop_main
        asyncio.run(desktop_main())
    elif role == 'http':
        settings = json.loads((RUNTIME / 'deployment.json').read_text(encoding='utf-8'))
        sys.argv = ['mcp-proxy', '--host', '127.0.0.1', '--port', str(settings['port']),
                    '--stateless', '--pass-environment', '--initialization-timeout', '30',
                    '--allowed-host', settings['origin_hostname'],
                    '--', sys.executable, str(HERE / 'run.py'), 'stdio']
        runpy.run_module('mcp_proxy', run_name='__main__')
    elif role == 'doctor':
        from desktop_bridge import alias_call
        print(json.dumps(asyncio.run(alias_call('codex_health_summary', {}))))
    else:
        raise SystemExit('Expected stdio, http, or doctor')


if __name__ == '__main__':
    main()
