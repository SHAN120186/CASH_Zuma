import importlib
import os
import unittest
from unittest.mock import patch

import app.bank_statement_features as features


class EarlyLinkFeatureTest(unittest.TestCase):
	def test_scope(self):
		try:
			with patch.dict(os.environ, {}, clear=True):
				importlib.reload(features)
				assert not features.early_link_enabled(2)
				for value in ("", "0", "-2", "2,3", " 2", "9999999999"):
					os.environ["EARLY_LINK_COMPANY_ID"] = value
					importlib.reload(features)
					assert not features.early_link_enabled(2)
				os.environ["EARLY_LINK_COMPANY_ID"] = "2"
				importlib.reload(features)
				assert features.early_link_enabled(2)
				assert all(not features.early_link_enabled(value) for value in (1, 3, 0, "2", 2.0, True, None))
		finally:
			importlib.reload(features)
