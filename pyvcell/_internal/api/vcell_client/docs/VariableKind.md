# VariableKind

Where the variable's values live: on volume elements, membrane elements or contour elements; one value per volume, membrane or contour region; one value per time ('nonspatial'); at a point; from post-processing; or 'undetermined' for a function whose type could not be determined. A client must accept values it does not know.

## Enum

- `VOLUME` (value: `'volume'`)

- `MEMBRANE` (value: `'membrane'`)

- `CONTOUR` (value: `'contour'`)

- `VOLUME_MINUS_REGION` (value: `'volume-region'`)

- `MEMBRANE_MINUS_REGION` (value: `'membrane-region'`)

- `CONTOUR_MINUS_REGION` (value: `'contour-region'`)

- `NONSPATIAL` (value: `'nonspatial'`)

- `POINT` (value: `'point'`)

- `POST_MINUS_PROCESSING` (value: `'post-processing'`)

- `UNDETERMINED` (value: `'undetermined'`)

[[Back to Model list]](../README.md#documentation-for-models) [[Back to API list]](../README.md#documentation-for-api-endpoints) [[Back to README]](../README.md)
