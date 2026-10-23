import importlib.util
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_example(name: str):
    path = os.path.join(ROOT, "examples", f"{name}.py")
    spec = importlib.util.spec_from_file_location(f"example_{name}", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ExampleTests(unittest.TestCase):
    def test_x86_example(self):
        module = load_example("x86_64_generic")
        firmware = module.firmware
        self.assertEqual(firmware.target, "x86")
        self.assertEqual(firmware.subtarget, "64")
        self.assertTrue(firmware.packages)
        self.assertTrue(firmware.getActions())

    def test_airpi_example(self):
        module = load_example("airpi_ap3000m")
        firmware = module.firmware
        self.assertEqual(firmware.target, "mediatek")
        self.assertEqual(firmware.subtarget, "filogic")
        self.assertTrue(firmware.getActions())


if __name__ == "__main__":
    unittest.main()
