#include "UECliFabLibrary.h"

#include "Dom/JsonObject.h"
#include "Framework/Commands/UIAction.h"
#include "ToolMenus.h"
#include "JsonObjectConverter.h"
#include "Modules/ModuleManager.h"
#include "Serialization/JsonReader.h"
#include "Serialization/JsonSerializer.h"
#include "UObject/StructOnScope.h"
#include "UObject/UnrealType.h"

#include UE_INLINE_GENERATED_CPP_BY_NAME(UECliFabLibrary)

IMPLEMENT_MODULE(FDefaultModuleImpl, UECliFab)

namespace UECliFab
{
	UClass* FindFabClass(const TCHAR* Path)
	{
		if (!FModuleManager::Get().IsModuleLoaded(TEXT("Fab")))
		{
			FModuleManager::Get().LoadModule(TEXT("Fab"));
		}
		return FindObject<UClass>(nullptr, Path);
	}

	/** UFabBrowserApi's default object: its UFUNCTIONs used here keep no per-instance state. */
	UObject* FabApi(UFunction*& OutFunction, FName FunctionName, FString& OutError)
	{
		UClass* Class = FindFabClass(TEXT("/Script/Fab.FabBrowserApi"));
		if (!Class)
		{
			OutError = TEXT("Fab plugin not loaded (/Script/Fab.FabBrowserApi missing)");
			return nullptr;
		}
		OutFunction = Class->FindFunctionByName(FunctionName);
		if (!OutFunction)
		{
			OutError = FString::Printf(TEXT("UFabBrowserApi::%s not found (Fab plugin changed?)"), *FunctionName.ToString());
			return nullptr;
		}
		return Class->GetDefaultObject();
	}
}

bool UUECliFabLibrary::IsFabAvailable()
{
	return UECliFab::FindFabClass(TEXT("/Script/Fab.FabBrowserApi")) != nullptr;
}

FString UUECliFabLibrary::GetAuthToken()
{
	FString Error;
	UFunction* Function = nullptr;
	UObject* Api = UECliFab::FabApi(Function, TEXT("GetAuthToken"), Error);
	if (!Api)
	{
		return FString();
	}
	FStructOnScope Params(Function);
	Api->ProcessEvent(Function, Params.GetStructMemory());
	const FStrProperty* Ret = CastField<FStrProperty>(Function->GetReturnProperty());
	return Ret ? Ret->GetPropertyValue_InContainer(Params.GetStructMemory()) : FString();
}

FString UUECliFabLibrary::OpenFabTab()
{
	// The Fab plugin opens its tabs from private code (FFabBrowser) and its menu entries' actions are private in 5.8's
	// ToolMenus, so there's no public way to open one from here: the caller falls back to Login() / the user opening
	// Window > Fab once.
	return TEXT("can't open a Fab tab from code in this engine version: open Window > Fab once, or use --portal");
}

FString UUECliFabLibrary::Login()
{
	FString Error;
	UFunction* Function = nullptr;
	UObject* Api = UECliFab::FabApi(Function, TEXT("Login"), Error);
	if (!Api)
	{
		return Error;
	}
	FStructOnScope Params(Function);
	Api->ProcessEvent(Function, Params.GetStructMemory());
	return FString();
}

FString UUECliFabLibrary::AddToProject(const FString& DownloadUrl, const FString& MetadataJson)
{
	return CallWithMetadata(TEXT("AddToProject"), DownloadUrl, MetadataJson);
}

FString UUECliFabLibrary::InstallToProject(const FString& DownloadUrl, const FString& MetadataJson)
{
	return CallWithMetadata(TEXT("InstallToProject"), DownloadUrl, MetadataJson);
}

FString UUECliFabLibrary::CallWithMetadata(FName FunctionName, const FString& DownloadUrl, const FString& MetadataJson)
{
	FString Error;
	UFunction* Function = nullptr;
	UObject* Api = UECliFab::FabApi(Function, FunctionName, Error);
	if (!Api)
	{
		return Error;
	}

	FStrProperty* UrlProp = CastField<FStrProperty>(Function->FindPropertyByName(TEXT("DownloadUrl")));
	FStructProperty* MetaProp = CastField<FStructProperty>(Function->FindPropertyByName(TEXT("AssetMetadata")));
	if (!UrlProp || !MetaProp)
	{
		return FString::Printf(TEXT("UFabBrowserApi::%s has an unexpected signature"), *FunctionName.ToString());
	}

	TSharedPtr<FJsonObject> Json;
	const TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(MetadataJson);
	if (!FJsonSerializer::Deserialize(Reader, Json) || !Json.IsValid())
	{
		return TEXT("metadata is not a JSON object");
	}

	FStructOnScope Params(Function);
	uint8* Memory = Params.GetStructMemory();
	UrlProp->SetPropertyValue_InContainer(Memory, DownloadUrl);
	FText Fail;
	if (!FJsonObjectConverter::JsonObjectToUStruct(Json.ToSharedRef(), MetaProp->Struct, MetaProp->ContainerPtrToValuePtr<void>(Memory), 0, 0, false, &Fail))
	{
		return FString::Printf(TEXT("metadata does not fit FFabAssetMetadata: %s"), *Fail.ToString());
	}

	Api->ProcessEvent(Function, Memory);
	return FString();
}

FString UUECliFabLibrary::FindLocalAssetPath(const FString& AssetId)
{
	UClass* Class = UECliFab::FindFabClass(TEXT("/Script/Fab.FabLocalAssets"));
	if (!Class)
	{
		return FString();
	}
	UObject* Cdo = Class->GetDefaultObject();
	FMapProperty* MapProp = CastField<FMapProperty>(Class->FindPropertyByName(TEXT("PathsListingID")));
	if (!MapProp || !MapProp->KeyProp->IsA<FStrProperty>() || !MapProp->ValueProp->IsA<FStrProperty>())
	{
		return FString();
	}
	FScriptMapHelper Helper(MapProp, MapProp->ContainerPtrToValuePtr<void>(Cdo));
	for (FScriptMapHelper::FIterator It = Helper.CreateIterator(); It; ++It)
	{
		const FString& Id = *reinterpret_cast<const FString*>(Helper.GetValuePtr(It));
		if (Id == AssetId)
		{
			return *reinterpret_cast<const FString*>(Helper.GetKeyPtr(It));
		}
	}
	return FString();
}
