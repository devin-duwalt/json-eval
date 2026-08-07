SELECT
    [name] AS [vessel_name],
    [start] AS [offhire_start],
    [end] AS [offhire_end],
    [days],
    [hours],
    [minutes]
FROM dbo.[monthly_suezmax__offhire_owners_vessels]
WHERE [ownername] = 'Euronav'
ORDER BY [start]