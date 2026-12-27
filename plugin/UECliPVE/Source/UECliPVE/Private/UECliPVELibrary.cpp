#include "UECliPVELibrary.h"

#include "AssetRegistry/AssetRegistryModule.h"
#include "DataTypes/PVData.h"
#include "DynamicMesh/DynamicMesh3.h"
#include "DynamicMesh/DynamicMeshAttributeSet.h"
#include "DynamicMeshToMeshDescription.h"
#include "Engine/StaticMesh.h"
#include "GeometryCollection/GeometryCollection.h"
#include "Materials/MaterialInterface.h"
#include "MeshDescription.h"
#include "Misc/PackageName.h"
#include "PCGDefaultExecutionSource.h"
#include "PCGGraph.h"
#include "PCGNode.h"
#include "PCGPin.h"
#include "PCGEdge.h"
#include "PCGGraphExecutionInspection.h"
#include "PCGData.h"
#include "PlanarCut.h"
#include "ProceduralVegetation.h"
#include "StaticMeshAttributes.h"
#include "Subsystems/IPCGBaseSubsystem.h"
#include "UObject/SavePackage.h"
#include "UObject/StrongObjectPtr.h"

namespace
{
	TStrongObjectPtr<UPCGDefaultExecutionSource> GSource;

	bool IsExportNode(const UPCGNode* Node)
	{
		const UPCGSettings* S = Node ? Node->GetSettings() : nullptr;
		return S && S->GetClass()->GetName() == TEXT("PVExportSettings");
	}

	/** The Export node's mesh name (FPVExportParams::MeshName, read by reflection: the settings class is not exported). */
	FString ExportMeshName(const UPCGNode* Node)
	{
		const UPCGSettings* S = Node->GetSettings();
		if (const FStructProperty* P = CastField<FStructProperty>(S->GetClass()->FindPropertyByName(TEXT("ExportSettings"))))
		{
			const void* Params = P->ContainerPtrToValuePtr<void>(S);
			if (const FNameProperty* N = CastField<FNameProperty>(P->Struct->FindPropertyByName(TEXT("MeshName"))))
			{
				return N->GetPropertyValue_InContainer(Params).ToString();
			}
		}
		return FString();
	}

	/** What feeds the node's first input pin (the upstream output pin's inspected data). */
	const UPVData* InputData(const UPCGNode* Node)
	{
		if (!GSource.IsValid() || Node->GetInputPins().Num() == 0)
		{
			return nullptr;
		}
		const UPCGPin* In = Node->GetInputPins()[0];
		for (const UPCGEdge* Edge : In->Edges)
		{
			const UPCGPin* Up = Edge ? Edge->InputPin.Get() : nullptr;
			if (!Up)
			{
				continue;
			}
			FPCGStack Stack;
			Stack.PushFrame(GSource.Get());
			Stack.PushFrame(GSource->GetGraph());
			Stack.PushFrame(Up->Node);
			Stack.PushFrame(Up);
			const UPVData* Out = nullptr;
			GSource->GetExecutionState().GetInspection().InspectData(Stack, [&](const FPCGDataCollection& C)
			{
				for (const FPCGTaggedData& T : C.TaggedData)
				{
					if (const UPVData* D = Cast<UPVData>(T.Data))
					{
						Out = D;
						break;
					}
				}
			});
			if (Out)
			{
				return Out;
			}
		}
		return nullptr;
	}

	/** As the PVE exporter's CollectionToDynamicMesh: every transform's geometry, in the plant's space. */
	bool ToDynamicMesh(const FManagedArrayCollection& Collection, UE::Geometry::FDynamicMesh3& Out)
	{
		if (Collection.NumElements(FGeometryCollection::TransformGroup) == 0 || !Collection.HasAttribute("Transform", FGeometryCollection::TransformGroup))
		{
			return false;
		}
		const TUniquePtr<FGeometryCollection> Geo(Collection.NewCopy<FGeometryCollection>());
		if (!Geo.IsValid())
		{
			return false;
		}
		const TManagedArray<FTransform3f>& Bones = Collection.GetAttribute<FTransform3f>("Transform", FGeometryCollection::TransformGroup);
		TArray<int32> Indices;
		for (int32 I = 0; I < Bones.Num(); ++I)
		{
			Indices.Add(I);
		}
		FTransform Pivot;
		ConvertGeometryCollectionToDynamicMesh(Out, Pivot, false, *Geo, false, Bones.GetConstArray(), true, Indices);
		return Out.TriangleCount() > 0;
	}

	TArray<FString> MaterialPaths(const FManagedArrayCollection& Collection)
	{
		TArray<FString> Paths;
		if (Collection.HasAttribute("MaterialPath", FGeometryCollection::MaterialGroup))
		{
			Paths = Collection.GetAttribute<FString>("MaterialPath", FGeometryCollection::MaterialGroup).GetConstArray();
		}
		return Paths;
	}

	TArray<int32> TrisPerMaterial(const UE::Geometry::FDynamicMesh3& Mesh)
	{
		TArray<int32> Count;
		const UE::Geometry::FDynamicMeshMaterialAttribute* Ids = Mesh.HasAttributes() ? Mesh.Attributes()->GetMaterialID() : nullptr;
		for (const int32 T : Mesh.TriangleIndicesItr())
		{
			const int32 M = Ids ? FMath::Max(Ids->GetValue(T), 0) : 0;
			if (Count.Num() <= M)
			{
				Count.SetNumZeroed(M + 1);
			}
			++Count[M];
		}
		return Count;
	}

	FString Quote(const FString& S)
	{
		return TEXT("\"") + S.ReplaceCharWithEscapedChar() + TEXT("\"");
	}
}

FString UUECliPVELibrary::StartGenerate(const FString& AssetPath)
{
	UProceduralVegetation* Asset = LoadObject<UProceduralVegetation>(nullptr, *AssetPath);
	if (!Asset)
	{
		return FString::Printf(TEXT("not a ProceduralVegetation asset: %s"), *AssetPath);
	}
	UPCGGraphInterface* Graph = Asset->GetGraph();
	if (!Graph)
	{
		return TEXT("the asset has no graph");
	}
	GSource.Reset(IPCGBaseSubsystem::CreateExecutionSource<UPCGDefaultExecutionSource>({ .GraphInterface = Graph }));
	if (!GSource.IsValid())
	{
		return TEXT("could not create a PCG execution source");
	}
	GSource->GetExecutionState().GetInspection().EnableInspection();
	GSource->Generate();
	return FString();
}

bool UUECliPVELibrary::IsGenerating()
{
	return GSource.IsValid() && GSource->GetExecutionState().IsGenerating();
}

FString UUECliPVELibrary::ListExports()
{
	if (!GSource.IsValid() || !GSource->GetGraph())
	{
		return TEXT("[]");
	}
	TArray<FString> Rows;
	for (const UPCGNode* Node : GSource->GetGraph()->GetNodes())
	{
		if (!IsExportNode(Node))
		{
			continue;
		}
		const UPVData* Data = InputData(Node);
		int32 Verts = 0, Tris = 0;
		TArray<FString> Mats;
		if (Data)
		{
			UE::Geometry::FDynamicMesh3 Mesh;
			if (ToDynamicMesh(Data->GetCollection(), Mesh))
			{
				Verts = Mesh.VertexCount();
				Tris = Mesh.TriangleCount();
			}
			for (const FString& M : MaterialPaths(Data->GetCollection()))
			{
				Mats.Add(Quote(M));
			}
		}
		Rows.Add(FString::Printf(TEXT("{\"node\": %s, \"mesh\": %s, \"has_data\": %s, \"data_class\": %s, \"vertices\": %d, \"triangles\": %d, \"materials\": [%s]}"),
			*Quote(Node->GetNodeTitle(EPCGNodeTitleType::ListView).ToString()), *Quote(ExportMeshName(Node)), Data ? TEXT("true") : TEXT("false"),
			*Quote(Data ? Data->GetClass()->GetName() : FString()), Verts, Tris, *FString::Join(Mats, TEXT(", "))));
	}
	return TEXT("[") + FString::Join(Rows, TEXT(", ")) + TEXT("]");
}

FString UUECliPVELibrary::ExportStaticMesh(const FString& ExportName, const FString& PackagePath)
{
	if (!GSource.IsValid() || !GSource->GetGraph())
	{
		return TEXT("ERROR: no generated graph (StartGenerate first)");
	}
	if (GSource->GetExecutionState().IsGenerating())
	{
		return TEXT("ERROR: still generating");
	}
	const UPCGNode* Found = nullptr;
	for (const UPCGNode* Node : GSource->GetGraph()->GetNodes())
	{
		if (IsExportNode(Node) && (ExportMeshName(Node) == ExportName || Node->GetNodeTitle(EPCGNodeTitleType::ListView).ToString() == ExportName))
		{
			Found = Node;
			break;
		}
	}
	if (!Found)
	{
		return FString::Printf(TEXT("ERROR: no Export node named %s"), *ExportName);
	}
	const UPVData* Data = InputData(Found);
	if (!Data)
	{
		return TEXT("ERROR: the Export node has no input data (graph not generated, or nothing connected)");
	}
	UE::Geometry::FDynamicMesh3 Mesh;
	if (!ToDynamicMesh(Data->GetCollection(), Mesh))
	{
		return TEXT("ERROR: the collection holds no geometry");
	}
	const TArray<FString> Paths = MaterialPaths(Data->GetCollection());

	// A plain static mesh: Nanite off (its source mesh is the geometry itself), no lightmap UVs, normals as built.
	if (!FPackageName::IsValidLongPackageName(PackagePath))
	{
		return FString::Printf(TEXT("ERROR: not a valid package path: %s"), *PackagePath);
	}
	const FString Name = FPackageName::GetShortName(PackagePath);
	UPackage* Pkg = CreatePackage(*PackagePath);
	Pkg->FullyLoad();
	UStaticMesh* SM = FindObject<UStaticMesh>(Pkg, *Name);
	const bool bNew = SM == nullptr;
	if (bNew)
	{
		SM = NewObject<UStaticMesh>(Pkg, *Name, RF_Public | RF_Standalone | RF_Transactional);
	}
	SM->PreEditChange(nullptr);
	SM->GetStaticMaterials().Reset();
	const TArray<int32> PerMat = TrisPerMaterial(Mesh);
	const int32 NumSlots = FMath::Max(PerMat.Num(), Paths.Num());
	for (int32 I = 0; I < NumSlots; ++I)
	{
		UMaterialInterface* M = Paths.IsValidIndex(I) ? LoadObject<UMaterialInterface>(nullptr, *Paths[I], nullptr, LOAD_NoWarn | LOAD_Quiet) : nullptr;
		const FName Slot(*FString::Printf(TEXT("Slot%d"), I));
		SM->GetStaticMaterials().Add(FStaticMaterial(M, Slot, Slot));
	}
	FMeshDescription MD;
	FStaticMeshAttributes Attr(MD);
	Attr.Register();
	FDynamicMeshToMeshDescription Conv;
	Conv.Convert(&Mesh, MD, false);
	// Polygon groups follow the material IDs: name them after the slots so each section takes its material.
	TPolygonGroupAttributesRef<FName> SlotNames = Attr.GetPolygonGroupMaterialSlotNames();
	int32 G = 0;
	for (const FPolygonGroupID PG : MD.PolygonGroups().GetElementIDs())
	{
		SlotNames[PG] = FName(*FString::Printf(TEXT("Slot%d"), G++));
	}
	SM->SetNumSourceModels(1);
	FStaticMeshSourceModel& Src = SM->GetSourceModel(0);
	Src.BuildSettings.bRecomputeNormals = false;
	Src.BuildSettings.bRecomputeTangents = true;
	Src.BuildSettings.bGenerateLightmapUVs = false;
	FMeshNaniteSettings Nanite = SM->GetNaniteSettings();
	Nanite.bEnabled = false;
	SM->SetNaniteSettings(Nanite);
	SM->CreateMeshDescription(0, MoveTemp(MD));
	SM->CommitMeshDescription(0);
	SM->Build(false);
	SM->PostEditChange();
	SM->MarkPackageDirty();
	if (bNew)
	{
		FAssetRegistryModule::AssetCreated(SM);
	}
	FSavePackageArgs Args;
	Args.TopLevelFlags = RF_Public | RF_Standalone;
	const FString File = FPackageName::LongPackageNameToFilename(PackagePath, FPackageName::GetAssetPackageExtension());
	const bool bSaved = UPackage::SavePackage(Pkg, SM, *File, Args);

	const FBox B = SM->GetBoundingBox();
	TArray<FString> Per;
	for (int32 I = 0; I < PerMat.Num(); ++I)
	{
		Per.Add(FString::Printf(TEXT("{\"slot\": %d, \"material\": %s, \"triangles\": %d}"), I, *Quote(Paths.IsValidIndex(I) ? Paths[I] : FString()), PerMat[I]));
	}
	return FString::Printf(TEXT("{\"path\": %s, \"saved\": %s, \"vertices\": %d, \"triangles\": %d, \"sections\": [%s], \"bounds_min\": [%.1f, %.1f, %.1f], \"bounds_max\": [%.1f, %.1f, %.1f]}"),
		*Quote(PackagePath), bSaved ? TEXT("true") : TEXT("false"), Mesh.VertexCount(), Mesh.TriangleCount(), *FString::Join(Per, TEXT(", ")),
		B.Min.X, B.Min.Y, B.Min.Z, B.Max.X, B.Max.Y, B.Max.Z);
}

void UUECliPVELibrary::Reset()
{
	GSource.Reset();
}
