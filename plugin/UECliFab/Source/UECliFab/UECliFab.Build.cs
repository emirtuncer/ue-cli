using UnrealBuildTool;

public class UECliFab : ModuleRules
{
	public UECliFab(ReadOnlyTargetRules Target) : base(Target)
	{
		PCHUsage = PCHUsageMode.UseExplicitOrSharedPCHs;
		// No link dependency on the engine's Fab module (its API is private): everything goes
		// through UObject reflection on /Script/Fab.FabBrowserApi and /Script/Fab.FabLocalAssets.
		PublicDependencyModuleNames.AddRange(new string[] { "Core", "CoreUObject", "Engine" });
		PrivateDependencyModuleNames.AddRange(new string[] { "Json", "JsonUtilities", "Slate", "SlateCore", "ToolMenus" });
	}
}
