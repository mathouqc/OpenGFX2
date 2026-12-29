class SlopTown extends GSController {
	function Start();
	function Industries(first);
}

/* One industry of every kind, starting with number `first`, each as near to the middle of the map as it fits.
   Some kinds refuse to stand close to each other, so several pictures are needed. */
function SlopTown::Industries(first)
{
	local types = [];
	foreach (type, _ in GSIndustryTypeList()) types.append(type);
	for (local k = 0; k < (this.GetSetting("only") ? 1 : types.len()); k++) {
		local n = (first - 1 + k) % types.len() + 1, type = types[n - 1];
		local best = null;
		for (local d = 0; d < 10 && best == null; d++) {
			for (local x = -d; x <= d && best == null; x++) for (local y = -d; y <= d; y++) {
				if (abs(x) != d && abs(y) != d) continue;
				if (GSIndustryType.BuildIndustry(type, GSMap.GetTileIndex(30 + x, 30 + y))) { best = d; break; }
			}
		}
		GSLog.Info("industry " + n + " " + GSIndustryType.GetName(type) + ": " + (best == null ? GSError.GetLastErrorString() : "ring " + best));
	}
}

function SlopTown::Start()
{
	local first = this.GetSetting("industries");
	local size = this.GetSetting("houses");
	if (size > 0) {
		foreach (name, _ in GSTown) if (name.find("House") != null || name.find("Town") != null) GSLog.Info(name);
		if (!GSTown.FoundTown(GSMap.GetTileIndex(32, 32), GSTown.TOWN_SIZE_LARGE, true, GSTown.ROAD_LAYOUT_3x3, null)) GSLog.Error(GSError.GetLastErrorString());
		foreach (t, _ in GSTownList()) {
			if (GSMap.DistanceManhattan(GSTown.GetLocation(t), GSMap.GetTileIndex(32, 32)) > 3) continue;
			for (local n = 0; n < size; n++) GSTown.ExpandTown(t, 1);
			GSLog.Info("houses: " + GSTown.GetHouseCount(t));
		}
	}
	if (first > 0) this.Industries(first);  // after the town: banks want a large one
	while (true) this.Sleep(1000);
}
