using UnrealBuildTool;

public class UECliPVE : ModuleRules
{
	public UECliPVE(ReadOnlyTargetRules Target) : base(Target)
	{
		PCHUsage = PCHUsageMode.UseExplicitOrSharedPCHs;
		PublicDependencyModuleNames.AddRange(new string[] { "Core", "CoreUObject", "Engine" });
		// PCG execution + inspection (public API), UPVData (ProceduralVegetation public), the geometry-collection -> dynamic mesh
		// conversion (PlanarCut), and the static mesh build from a mesh description.
		PrivateDependencyModuleNames.AddRange(new string[] {
			"PCG", "ProceduralVegetation", "Chaos", "PlanarCut", "GeometryCore", "GeometryFramework", "DynamicMesh",
			"MeshConversion", "MeshDescription", "StaticMeshDescription", "UnrealEd", "AssetRegistry", "Json"
		});
	}
}
