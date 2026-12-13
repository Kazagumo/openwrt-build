import importlib.util
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_example(name: str):
    path = os.path.join(ROOT, "examples", f"{name}.py")
    return load_module(f"example_{name}", path)


def load_recipe(name: str):
    path = os.path.join(ROOT, f"{name}.py")
    return load_module(f"recipe_{name}", path)


def load_module(module_name: str, path: str):
    spec = importlib.util.spec_from_file_location(module_name, path)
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
        self.assertTrue(firmware.buildtarget)
        self.assertEqual(
            firmware.default_buildtarget().target_name, "编译"
        )
        self.assertTrue(firmware.getActions())
        self.assertIn("callBuildTarget", module.__dict__)

    def test_airpi_recipe_enables_kernel_btf(self):
        # honk reads /sys/kernel/btf/vmlinux; the kernel has to carry BTF and
        # vmlinux-btf-builtin only stands in for the detached blob package.
        module = load_recipe("airpi_ap3000m")
        self.assertIn(
            "CONFIG_KERNEL_DEBUG_INFO_BTF=y", module.kernel_config
        )
        self.assertIn("CONFIG_KERNEL_DEBUG_INFO=y", module.kernel_config)
        self.assertIn(
            "CONFIG_KERNEL_DEBUG_INFO_REDUCED=n", module.kernel_config
        )
        packages = {pkg.name for pkg in module.firmware.packages}
        self.assertIn("vmlinux-btf-builtin", packages)

    def test_airpi_example(self):
        module = load_example("airpi_ap3000m")
        firmware = module.firmware
        self.assertEqual(firmware.target, "mediatek")
        self.assertEqual(firmware.subtarget, "filogic")
        self.assertTrue(firmware.buildtarget)
        self.assertEqual(
            firmware.default_buildtarget().target_name, "编译"
        )
        self.assertTrue(firmware.getActions())
        self.assertIn("callBuildTarget", module.__dict__)


if __name__ == "__main__":
    unittest.main()
