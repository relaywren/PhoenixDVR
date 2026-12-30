#!/usr/bin/env python3
"""Apply the signed optional picture once per image, keeping a verified backup."""
import importlib.util
import hashlib
import json
from pathlib import Path
import time

HERE = Path(__file__).resolve().parent
STORE = Path('/mnt/recording-disk/phoenix-pvr')


def apply():
    image = (HERE/'phoenix-boot-splash.raw').read_bytes()
    digest = hashlib.sha256(image).hexdigest()
    receipt = STORE/'settings/boot-splash-update.json'
    # A successful application is not repeated if the owner restores the stock
    # picture later. A new image receives its own one-time application.
    if receipt.is_file() and json.loads(receipt.read_text()).get('sha256') == digest:
        return
    spec = importlib.util.spec_from_file_location('phoenix_boot_splash', HERE/'phoenix-boot-splash.py')
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    stamp = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())
    result = module.install(image, backups=[STORE/'backups/boot-splash'/('splash-'+stamp)])
    print(result)
    if result in (module.ALREADY, module.WRITTEN):
        temporary = receipt.with_suffix('.new')
        temporary.write_text(json.dumps({'sha256': digest, 'result': result})+'\n', encoding='utf-8', newline='\n')
        temporary.replace(receipt)


if __name__ == '__main__':
    apply()
