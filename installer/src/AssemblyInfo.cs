using System.Reflection;
using System.Runtime.InteropServices;

// Windows file properties for PhoenixSetup.exe. Kept generic: no personal or organisation names.
[assembly: AssemblyTitle("Phoenix Setup")]
[assembly: AssemblyDescription("Prepares a USB stick and installs or updates Phoenix on a supported DVR.")]
[assembly: AssemblyProduct("Phoenix")]
[assembly: AssemblyCompany("Phoenix")]
[assembly: AssemblyCopyright("Phoenix contributors")]
#if FACTORY_TEST
[assembly: AssemblyVersion("2026.12.15.4402")]
[assembly: AssemblyFileVersion("2026.12.15.4402")]
[assembly: AssemblyInformationalVersion("2026.12.13-build44-ipfix1")]
#elif LEGACY_SETUP
[assembly: AssemblyVersion("2026.12.17.4413")]
[assembly: AssemblyFileVersion("2026.12.17.4413")]
[assembly: AssemblyInformationalVersion("2026.12.17-build44-legacy")]
#else
[assembly: AssemblyVersion("2026.12.17.4417")]
[assembly: AssemblyFileVersion("2026.12.17.4417")]
[assembly: AssemblyInformationalVersion("2026.12.17-build44")]
#endif
[assembly: ComVisible(false)]
