# Group debate compatibility and membership lifecycle

- Public home/search/list queries continue to exclude group debates. A member's own `GET /v1/me/debates` also lists debates they joined in their **current** groups. Group rows add a string `spaceId`; public rows keep their original shape. The group kind can be `CUSTOM` (5–10,080 minutes).
- Group debate reads, including participation trends, require current active group membership. Group reports require OWNER or MANAGER. The result endpoint respects `resultVisibility`, and drafts are not part of the default group debate list.
- Group opinion lists and threads include a viewer-relative boolean `isAuthor`. It does not reveal the author's account ID. Real-name mode uses `authorDisplayName` and `anonymousNo: null`. Group management and report responses are private and non-cacheable.
- Report counts and group member lists exclude inactive accounts. Leaving a group removes the member from its current counts while keeping debate history. Withdrawing a service account also clears any group display names and omits that account from real-name report identities. A previously finalized aggregate remains intact. If the last owner withdraws, the group is archived; remaining authorized organizers can still read reports.
- Apply the backend migrations and check the API before connecting a client that depends on group APIs. The new data migration handles previously withdrawn members from earlier group deployments. It does not restore withdrawn users' display names if rolled back.

Group publication costs and shared settlement rewards are unchanged.
