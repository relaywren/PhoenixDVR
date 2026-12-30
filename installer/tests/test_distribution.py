import hashlib,importlib.util,json,tempfile,unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('distribution',ROOT/'tools/package-distribution.py')
distribution=importlib.util.module_from_spec(spec);spec.loader.exec_module(distribution)

class DistributionTests(unittest.TestCase):
 def labels(self,root):
  (root/'src').mkdir()
  (root/'PROJECT.json').write_text(json.dumps({'version':'2026.12.29-build62'}))
  (root/'src/Program.cs').write_text('public const string Phoenix=LearningRelease.Version; public static readonly string App=LearningRelease.Version.Substring(0);')
  (root/'src/LearningRelease.cs').write_text('public const string Version="2026.12.29-build62";')
  (root/'README.md').write_text('Use the bundled build62 signed update: phoenix-update-2026-12-29-build62.tar.gz')
 def test_release_labels_and_readme_match_the_bundled_update(self):
  with tempfile.TemporaryDirectory() as d:
   root=Path(d);self.labels(root)
   distribution.validate_release_labels(root,'2026.12.29-build62','phoenix-update-2026-12-29-build62.tar.gz')
 def test_stale_readme_filename_or_build_number_is_rejected(self):
  for before,after in (('build62.tar.gz','build61.tar.gz'),('bundled build62','bundled build61')):
   with tempfile.TemporaryDirectory() as d:
    root=Path(d);self.labels(root);p=root/'README.md';p.write_text(p.read_text().replace(before,after))
    with self.assertRaisesRegex(ValueError,'README'):
     distribution.validate_release_labels(root,'2026.12.29-build62','phoenix-update-2026-12-29-build62.tar.gz')
 def test_stale_footer_or_companion_pin_is_rejected(self):
  for name in ('Program.cs','LearningRelease.cs'):
   with tempfile.TemporaryDirectory() as d:
    root=Path(d);self.labels(root);(root/'src'/name).write_text('public const string Phoenix="2026.12.29-build61";')
    with self.assertRaises(ValueError):
     distribution.validate_release_labels(root,'2026.12.29-build62','phoenix-update-2026-12-29-build62.tar.gz')
 def payload(self,root,data):
  (root/'phoenix').mkdir();path=root/'phoenix/SHA256SUMS';path.write_bytes(data)
  (root/'payload.json').write_text(json.dumps({'Files':[{'Path':'phoenix/SHA256SUMS','Bytes':len(data),'Sha256':hashlib.sha256(data).hexdigest()}]}))
 def test_lf_payload_is_accepted(self):
  with tempfile.TemporaryDirectory() as d:
   root=Path(d);self.payload(root,b'hash  file\n');distribution.validate_payload(root)
 def test_crlf_is_rejected_even_when_manifest_hash_matches(self):
  with tempfile.TemporaryDirectory() as d:
   root=Path(d);self.payload(root,b'hash  file\r\n')
   with self.assertRaisesRegex(ValueError,'LF endings'):distribution.validate_payload(root)
 def test_normalization_requires_updated_manifest(self):
  with tempfile.TemporaryDirectory() as d:
   root=Path(d);self.payload(root,b'hash  file\r\n');(root/'phoenix/SHA256SUMS').write_bytes(b'hash  file\n')
   with self.assertRaisesRegex(ValueError,'manifest mismatch'):distribution.validate_payload(root)
