"""Run both preflight scripts without real credentials or model calls."""
import os
from pathlib import Path
import subprocess
import tempfile
import yaml

for filename, job in [('claude-agent', 'claude'), ('reusable-weekly-maintenance', 'preflight')]:
    workflow = yaml.safe_load(Path(f'.github/workflows/{filename}.yml').read_text())
    contract = workflow[True]['workflow_call']
    assert contract['secrets']['ANTHROPIC_API_KEY']['required'] is False
    step = workflow['jobs'][job]['steps'][0]
    assert step['id'] == 'auth'
    for api, oauth, expected in [
        ('false', 'false', 'none'),
        ('true', 'false', 'api-key'),
        ('false', 'true', 'oauth'),
        ('true', 'true', 'api-key'),
    ]:
        with tempfile.NamedTemporaryFile() as output:
            subprocess.run(['bash', '-c', step['run']], check=True, capture_output=True,
                           env=dict(PATH=os.environ['PATH'], HAS_API_KEY=api,
                                    HAS_OAUTH_TOKEN=oauth, GITHUB_OUTPUT=output.name))
            assert output.read().decode().strip() == 'mode=' + expected
    print(f'{filename}: four credential combinations passed')
