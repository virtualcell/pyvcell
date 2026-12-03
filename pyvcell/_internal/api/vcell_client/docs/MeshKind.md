# MeshKind

The kind of mesh: 'cartesian' (a regular grid of volume elements with membrane elements between them: VCell's finite volume solvers and field data), 'moving-boundary' (a regular grid whose front moves; only the grid is described), or 'chombo' (the Chombo embedded boundary solver's grid). A client must accept values it does not know.

## Enum

- `CARTESIAN` (value: `'cartesian'`)

- `MOVING_MINUS_BOUNDARY` (value: `'moving-boundary'`)

- `CHOMBO` (value: `'chombo'`)

[[Back to Model list]](../README.md#documentation-for-models) [[Back to API list]](../README.md#documentation-for-api-endpoints) [[Back to README]](../README.md)
