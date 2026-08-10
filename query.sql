SELECT
  "name",
  "ownerName",
  "contributionAfterParticipantAllocationPeriod"
FROM
  "monthly_vl_scrub__contribution_owners_vessels"
WHERE
  "pool" = 'VL Scrub'
  AND "segment" = 'VLCC'
ORDER BY
  "contributionAfterParticipantAllocationPeriod" DESC
LIMIT 1