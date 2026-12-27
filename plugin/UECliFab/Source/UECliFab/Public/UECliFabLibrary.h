// ue-cli Fab bridge: Python-callable wrappers around the engine Fab plugin (UFabBrowserApi).
// The Fab plugin's classes are private and its UFUNCTIONs are not BlueprintCallable, so Python
// cannot reach them; these statics call them through UObject reflection instead.

#pragma once

#include "CoreMinimal.h"
#include "Kismet/BlueprintFunctionLibrary.h"
#include "UECliFabLibrary.generated.h"

UCLASS()
class UUECliFabLibrary : public UBlueprintFunctionLibrary
{
	GENERATED_BODY()

public:
	/** True when the engine Fab plugin is loaded (UFabBrowserApi exists). */
	UFUNCTION(BlueprintCallable, Category = "ue-cli|Fab")
	static bool IsFabAvailable();

	/** The Fab plugin's current EOS access token ("" when not logged in). Never log it. */
	UFUNCTION(BlueprintCallable, Category = "ue-cli|Fab")
	static FString GetAuthToken();

	/**
	 * Opens a Fab tab (Window > Fab). The Fab plugin only attempts its silent persistent-auth login
	 * when a tab is created, so after an editor restart this is what makes GetAuthToken non-empty.
	 * Returns "" or an error.
	 */
	UFUNCTION(BlueprintCallable, Category = "ue-cli|Fab")
	static FString OpenFabTab();

	/** Starts the Fab plugin's account-portal login (opens the system browser). */
	UFUNCTION(BlueprintCallable, Category = "ue-cli|Fab")
	static FString Login();

	/**
	 * UFabBrowserApi::AddToProject(DownloadUrl, FFabAssetMetadata). MetadataJson holds the
	 * FFabAssetMetadata fields: AssetId, AssetName, AssetType ("unreal-engine" | "fbx" | "gltf" | "glb"),
	 * ListingType, AssetNamespace, DistributionPointBaseUrls [..], IsQuixel.
	 * For "unreal-engine" DownloadUrl is the signed BuildPatch manifest URL; the pack installs into
	 * <Project>/Content/<Pack>. Returns "" when the workflow was started, else an error.
	 */
	UFUNCTION(BlueprintCallable, Category = "ue-cli|Fab")
	static FString AddToProject(const FString& DownloadUrl, const FString& MetadataJson);

	/** UFabBrowserApi::InstallToProject (code plugins -> <Project>/Plugins). Returns "" or an error. */
	UFUNCTION(BlueprintCallable, Category = "ue-cli|Fab")
	static FString InstallToProject(const FString& DownloadUrl, const FString& MetadataJson);

	/** Content path the Fab plugin recorded for AssetId after an import (UFabLocalAssets), or "". */
	UFUNCTION(BlueprintCallable, Category = "ue-cli|Fab")
	static FString FindLocalAssetPath(const FString& AssetId);

private:
	static FString CallWithMetadata(FName FunctionName, const FString& DownloadUrl, const FString& MetadataJson);
};
