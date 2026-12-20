"""Exercise the CI build gates locally in disposable checkouts, without touching source."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import sys

def main():
    root=Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory() as tmp:
        dest=Path(tmp)
        for pattern in ('*.py','index.html','requirements.txt','install_models.sh'):
            for p in root.glob(pattern):
                shutil.copy2(p,dest/p.name)
        shutil.copytree(root/'GenAI_AWS_Developer_Pack',dest/'GenAI_AWS_Developer_Pack',ignore=shutil.ignore_patterns('*.pdf'))
        test=dest/'test_local.py'
        source=test.read_text()
        for broken in (True,False):
            test.write_text(source.replace('status_code==401','status_code==200',1) if broken else source)
            run=subprocess.run([sys.executable,'-m','pytest','-qx','test_local.py','test_workflow.py','test_cloud.py'],
                               cwd=tmp,capture_output=True,text=True,env=dict(os.environ,FORECAST_MODE='local',CW_EXPORT='0'))
            name='negative' if broken else 'fixed'
            (root/'evidence'/('local-'+name+'.txt')).write_text(run.stdout.replace(tmp,'[temporary directory]'))
            print(name,run.returncode,run.stdout.splitlines()[-1],flush=True)
            if broken:
                assert run.returncode==1 and 'assert 401 == 200' in run.stdout and not (dest/'forecast.zip').exists()
            else:
                run.check_returncode()
                subprocess.run([sys.executable,'package_app.py'],cwd=tmp,check=True)

if __name__=='__main__':
    main()
