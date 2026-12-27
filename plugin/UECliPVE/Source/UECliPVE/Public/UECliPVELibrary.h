// ue-cli Procedural Vegetation bridge: run a PVE graph in the editor and export what feeds its Export nodes as plain meshes.
// The PVE editor's exporter (PV::Export) is private and its trees ship as Nanite-only geometry (their editable source is a
// proxy), so this re-runs the graph through PCG's public execution + inspection API and builds the mesh itself.

#pragma once

#include "CoreMinimal.h"
#include "Kismet/BlueprintFunctionLibrary.h"
#include "UECliPVELibrary.generated.h"

UCLASS()
class UUECliPVELibrary : public UBlueprintFunctionLibrary
{
	GENERATED_BODY()

public:
	/** Starts generating the graph of a ProceduralVegetation asset (asynchronous: poll IsGenerating). Returns "" or an error. */
	UFUNCTION(BlueprintCallable, Category = "ue-cli|PVE")
	static FString StartGenerate(const FString& AssetPath);

	/** True while the graph started by StartGenerate is still running. */
	UFUNCTION(BlueprintCallable, Category = "ue-cli|PVE")
	static bool IsGenerating();

	/**
	 * The graph's Export nodes after generation, as JSON: [{node, mesh, has_data, vertices, triangles, materials:[...]}].
	 */
	UFUNCTION(BlueprintCallable, Category = "ue-cli|PVE")
	static FString ListExports();

	/**
	 * Builds the mesh feeding the Export node whose mesh name (or node title) is ExportName as a plain static mesh (Nanite off,
	 * source mesh kept) at PackagePath (e.g. /Game/TrunkSource/Beech_01_B_Source) and saves it. Returns a JSON report
	 * ({path, vertices, triangles, per-material triangles, bounds}) or "ERROR: ...".
	 */
	UFUNCTION(BlueprintCallable, Category = "ue-cli|PVE")
	static FString ExportStaticMesh(const FString& ExportName, const FString& PackagePath);

	/** Drops the execution source kept by StartGenerate. */
	UFUNCTION(BlueprintCallable, Category = "ue-cli|PVE")
	static void Reset();
};
