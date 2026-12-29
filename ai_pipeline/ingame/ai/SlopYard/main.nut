/* Two truck stops joined by a straight road and by a staircase road. The staircase keeps lorries turning,
 * which is the only time the game shows the N, E, S and W sprites. */
class SlopYard extends AIController {
	function Start();
	function Parade(depot, fleet);
	function Airports(at);
	function Trains(at, fleet);
	function Ships(at);
	function Planes(at);
	function Signals(at);
	function Waterside(at);
	function RoadWorks();
	function Trams(at);
}

/* One of every model of a generation (1 to 3), or every bus (4). Without orders they just drive around. */
function SlopYard::Parade(depot, fleet)
{
	/* Road vehicles start at engine 116: four buses, then three generations for each cargo. */
	local engines = [];
	local all = AIEngineList(AIVehicle.VT_ROAD);
	all.Sort(AIList.SORT_BY_ITEM, true);
	foreach (e, _ in all) {
		if (fleet == 4 ? e < 120 : e >= 120 && (e - 120) % 3 == fleet - 1) engines.append(e);
	}
	foreach (e in engines) AILog.Info(AIEngine.GetName(e));
	local count = engines.len() == 0 ? 0 : max(18, engines.len());
	for (local n = 0; n < count; n++) {
		local v = AIVehicle.BuildVehicle(depot, engines[n % engines.len()]);
		if (!AIVehicle.IsValidVehicle(v)) { AILog.Error("vehicle: " + AIError.GetLastErrorString()); continue; }
		AIVehicle.StartStopVehicle(v);
		this.Sleep(25);
	}
	AILog.Info("parade ready");
	while (true) this.Sleep(1000);
}

/* A ring of eight straights, one per direction, with every engine of a rail type (fleet 5 rail, 6 monorail,
 * 7 maglev) and a coach or wagon behind each. */
function SlopYard::Trains(at, fleet)
{
	local want = ["electrified", "monorail", "maglev"][fleet - 5];
	local type = null;
	foreach (r, _ in AIRailTypeList()) {
		if (AIRail.GetName(r).tolower().find(want) != null) type = r;
	}
	if (type == null && fleet == 5) type = 0;  // no electric engines in arctic and tropic
	if (type == null) { AILog.Error("no rail type " + want); return; }
	AIRail.SetCurrentRailType(type);
	local ring = [], x = 3, y = 0;
	foreach (leg in [[4, [[1, 0]]], [3, [[0, 1], [1, 0]]], [4, [[0, 1]]], [3, [[-1, 0], [0, 1]]],
			[4, [[-1, 0]]], [3, [[0, -1], [-1, 0]]], [4, [[0, -1]]], [3, [[1, 0], [0, -1]]]]) {
		for (local n = 0; n < leg[0]; n++) foreach (d in leg[1]) { ring.append(at(x, y)); x += d[0]; y += d[1]; }
	}
	local n = ring.len();
	for (local i = 0; i < n; i++) {
		if (!AIRail.BuildRail(ring[(i + n - 1) % n], ring[i], ring[(i + 1) % n])) AILog.Info("rail: " + AIError.GetLastErrorString());
	}
	/* The depot joins the first straight from inside the ring. */
	local depot = at(5, 1);
	AIRail.BuildRailDepot(depot, at(5, 0));
	AIRail.BuildRail(depot, at(5, 0), at(6, 0));
	for (local i = 4; i < n; i += 2) {
		if (!AIRail.BuildSignal(ring[i], ring[(i + n - 1) % n], AIRail.SIGNALTYPE_PBS_ONEWAY)) AILog.Info("signal: " + AIError.GetLastErrorString());
	}
	local engines = [], wagons = [];
	local all = AIEngineList(AIVehicle.VT_RAIL);
	all.Sort(AIList.SORT_BY_ITEM, true);
	foreach (e, _ in all) {
		if (!AIEngine.CanRunOnRail(e, type) || !AIEngine.HasPowerOnRail(e, type) && !AIEngine.IsWagon(e)) continue;
		if (AIEngine.IsWagon(e)) wagons.append(e); else engines.append(e);
	}
	foreach (e in engines) AILog.Info(AIEngine.GetName(e));
	engines.reverse();  // more than 7 trains jam the ring, so only the newest ones
	AILog.Info("wagons: " + wagons.len());
	foreach (i, e in engines) {
		if (i >= 7) break;
		local v = AIVehicle.BuildVehicle(depot, e);
		if (!AIVehicle.IsValidVehicle(v)) { AILog.Error("train: " + AIError.GetLastErrorString()); continue; }
		if (wagons.len() > 0 && AIEngine.GetCapacity(e) <= 0) {
			local w = AIVehicle.BuildVehicle(depot, wagons[i % wagons.len()]);
			if (AIVehicle.IsValidVehicle(w)) AIVehicle.MoveWagon(w, 0, v, 0);
		}
		AIVehicle.StartStopVehicle(v);
		this.Sleep(40);
	}
	AILog.Info("trains ready");
	while (true) this.Sleep(1000);
}

/* Buy two of every engine of a kind and send them round the given stations. */
function SlopYard::Send(kind, depots, stops, times)
{
	local all = AIEngineList(kind);
	all.Sort(AIList.SORT_BY_ITEM, true);
	local n = 0;
	for (local t = 0; t < times; t++) foreach (e, _ in all) {
		local v = AIVehicle.BuildVehicle(depots[n % depots.len()], e);
		if (!AIVehicle.IsValidVehicle(v)) { AILog.Error(AIEngine.GetName(e) + ": " + AIError.GetLastErrorString()); continue; }
		if (t == 0) AILog.Info(AIEngine.GetName(e));
		foreach (s in stops) AIOrder.AppendOrder(v, s, AIOrder.OF_NONE);
		AIOrder.SkipToOrder(v, n % stops.len());
		AIVehicle.StartStopVehicle(v);
		n++;
		this.Sleep(15);
	}
	AILog.Info("on their way: " + n);
	while (true) this.Sleep(1000);
}

/* Ships (fleet 8) go round eight buoys, in a basin made of canals. A map of open sea has no place for the town
 * that every map needs. */
function SlopYard::Ships(at)
{
	for (local x = -4; x < 13; x++) for (local y = -4; y < 13; y++) {
		if (!AIMarine.BuildCanal(at(x, y))) AILog.Info("canal: " + AIError.GetLastErrorString());
	}
	local stops = [];
	foreach (c in [[1, -2], [7, -2], [10, 1], [10, 7], [7, 10], [1, 10], [-2, 7], [-2, 1]]) {
		if (!AIMarine.BuildBuoy(at(c[0], c[1]))) AILog.Info("buoy: " + AIError.GetLastErrorString());
		stops.append(at(c[0], c[1]));
	}
	AIMarine.BuildWaterDepot(at(4, 4), at(5, 4));
	this.Send(AIVehicle.VT_WATER, [at(4, 4)], stops, 5);
}

/* Aircraft (fleet 9) fly between two airports next to each other. */
function SlopYard::Planes(at)
{
	local type = null;
	foreach (t in [AIAirport.AT_INTERNATIONAL, AIAirport.AT_LARGE, AIAirport.AT_SMALL]) {
		if (type == null && AIAirport.IsValidAirportType(t)) type = t;
	}
	local w = AIAirport.GetAirportWidth(type), stops = [at(4 - w, 0), at(5, 1)], depots = [];
	foreach (s in stops) {
		if (!AIAirport.BuildAirport(s, type, AIStation.STATION_NEW)) AILog.Error("airport: " + AIError.GetLastErrorString());
		depots.append(AIAirport.GetHangarOfAirport(s));
	}
	this.Send(AIVehicle.VT_AIR, depots, stops, 1);
}

/* Airports without aircraft: the modern ones (fleet 10), the old ones (11), helicopters only (12). Towns allow no more at once. */
function SlopYard::Airports(at)
{
	for (local x = -10; x < 18; x++) for (local y = -10; y < 18; y++) AITile.DemolishTile(at(x, y));
	local sets = [[[AIAirport.AT_INTERNATIONAL, 5, -4], [AIAirport.AT_LARGE, -4, 2], [AIAirport.AT_COMMUTER, 6, 9]],
		[[AIAirport.AT_SMALL, 3, 3], [AIAirport.AT_HELIPORT, 1, 2]], [[AIAirport.AT_HELIDEPOT, 2, 2], [AIAirport.AT_HELISTATION, 5, 5]]];
	foreach (a in sets[this.GetSetting("fleet") - 10]) {
		if (!AIAirport.BuildAirport(at(a[1], a[2]), a[0], AIStation.STATION_NEW)) AILog.Error("airport " + a[0] + ": " + AIError.GetLastErrorString());
	}
	while (true) this.Sleep(1000);
}

/* Six lines next to each other, one per kind of signal. Fleet 14 shows them from one side, fleet 15 turned by 90 degrees. A train
 * that goes to and fro turns some of the signals red. Before 1950 the game builds semaphores. */
function SlopYard::Signals(at)
{
	local turned = this.GetSetting("fleet") == 15, side = turned ? -1 : 1;
	for (local x = -9; x < 18; x++) for (local y = -9; y < 18; y++) AITile.DemolishTile(at(x, y));
	AIRail.SetCurrentRailType(0);
	local engine = null;
	foreach (e, _ in AIEngineList(AIVehicle.VT_RAIL)) if (!AIEngine.IsWagon(e) && AIEngine.CanRunOnRail(e, 0)) engine = e;
	local kinds = [AIRail.SIGNALTYPE_NORMAL_TWOWAY, AIRail.SIGNALTYPE_ENTRY_TWOWAY, AIRail.SIGNALTYPE_EXIT_TWOWAY,
		AIRail.SIGNALTYPE_COMBO_TWOWAY, AIRail.SIGNALTYPE_PBS, AIRail.SIGNALTYPE_PBS_ONEWAY];
	foreach (k, kind in kinds) {
		local x = turned ? -5 + 2 * k : 5 - 2 * k, y = turned ? 3 + 2 * k : -5 + 2 * k;
		local line = [], depot = null;
		foreach (leg in [[5, [[1, 0]]], [3, [[1, 0], [0, side]]], [6, [[0, side]]]]) {
			for (local n = 0; n < leg[0]; n++) foreach (d in leg[1]) { line.append(at(x, y)); x += d[0]; y += d[1]; }
			if (depot == null) depot = [at(x - 4, y - side), at(x - 4, y), at(x - 3, y)];
		}
		for (local i = 1; i + 1 < line.len(); i++) {
			if (!AIRail.BuildRail(line[i - 1], line[i], line[i + 1])) AILog.Info("rail: " + AIError.GetLastErrorString());
		}
		AIRail.BuildRailDepot(depot[0], depot[1]);
		AIRail.BuildRail(depot[0], depot[1], depot[2]);
		for (local i = 3; i + 2 < line.len(); i++) {
			local to = (i / 2) % 2 ? line[i - 1] : line[i + 1];
			if (i % 2 && !AIRail.BuildSignal(line[i], to, kind)) AILog.Info("signal: " + AIError.GetLastErrorString());
		}
		if (engine != null && k < 4) {
			local v = AIVehicle.BuildVehicle(depot[0], engine);
			if (AIVehicle.IsValidVehicle(v)) AIVehicle.StartStopVehicle(v); else AILog.Info("train: " + AIError.GetLastErrorString());
		}
	}
	AILog.Info("signals ready");
	while (true) this.Sleep(1000);
}

/* Two plateaus with a valley between them (fleet 16): locks, docks, an aqueduct, ship depots, tunnels in both directions,
 * a rail waypoint and a depot of every kind of track. */
function SlopYard::Waterside(at)
{
	local say = function (what, ok) { if (!ok) AILog.Info(what + ": " + AIError.GetLastErrorString()); };
	for (local x = -9; x < 16; x++) for (local y = -6; y < 13; y++) AITile.DemolishTile(at(x, y));
	foreach (x in [6, -7]) {  // heights belong to the north corners, so the area is one tile larger than the plateau
		say("raise", AITile.RaiseTile(at(x, -4), AITile.SLOPE_N));
		say("level", AITile.LevelTiles(at(x, -4), at(x == 6 ? 14 : 0, 4)));
	}
	local canal = function (x0, x1, y0, y1) : (at) { for (local x = x0; x <= x1; x++) for (local y = y0; y <= y1; y++) AIMarine.BuildCanal(at(x, y)); };
	foreach (c in [[5, 0], [0, 0], [8, 4]]) say("lock", AIMarine.BuildLock(at(c[0], c[1])));
	canal(2, 3, 0, 0); canal(7, 9, 0, 0); canal(-4, -2, 0, 0); canal(8, 8, 1, 2); canal(8, 8, 6, 8);
	canal(1, 4, -3, -2); canal(10, 12, 5, 8); canal(9, 9, 7, 8);
	foreach (c in [[5, -2], [0, -2], [11, 4]]) say("dock", AIMarine.BuildDock(at(c[0], c[1]), AIStation.STATION_NEW));
	say("aqueduct", AIBridge.BuildBridge(AIVehicle.VT_WATER, 0, at(5, 2), at(0, 2)));
	canal(6, 7, 2, 2); canal(-2, -1, 2, 2);
	canal(0, 4, 6, 10);
	say("ship depot", AIMarine.BuildWaterDepot(at(1, 7), at(2, 7)));
	say("ship depot", AIMarine.BuildWaterDepot(at(4, 8), at(4, 9)));
	say("buoy", AIMarine.BuildBuoy(at(11, 7)));
	say("road tunnel", AITunnel.BuildTunnel(AIVehicle.VT_ROAD, at(5, 3)));
	say("road tunnel", AITunnel.BuildTunnel(AIVehicle.VT_ROAD, at(-6, 4)));
	local k = 0;
	foreach (r, _ in AIRailTypeList()) {
		AIRail.SetCurrentRailType(r);
		AILog.Info(AIRail.GetName(r));
		if (k < 3) say("rail tunnel", AITunnel.BuildTunnel(AIVehicle.VT_RAIL, k < 2 ? at(-2 - 2 * k, 4) : at(5, -4)));
		say("depot", AIRail.BuildRailDepot(at(-7 + 3 * k, 8), at(-6 + 3 * k, 8)));
		say("depot", AIRail.BuildRailDepot(at(7 + 2 * k, 10), at(7 + 2 * k, 11)));
		if (k == 0) for (local x = -6; x < 0; x++) AIRail.BuildRail(at(x - 1, 6), at(x, 6), at(x + 1, 6));
		if (k == 0) for (local x = -5; x < 0; x += 2) say("waypoint", AIRail.BuildRailWaypoint(at(x, 6)));
		k++;
	}
	AILog.Info("waterside ready");
	while (true) this.Sleep(1000);
}

/* Fleet 17, with TOWN=100: pay the town to dig up its roads, again and again. */
function SlopYard::RoadWorks()
{
	while (true) {
		foreach (t, _ in AITownList()) {
			AITown.PerformTownAction(t, AITown.TOWN_ACTION_BUILD_STATUE);
			if (!AITown.PerformTownAction(t, AITown.TOWN_ACTION_ROAD_REBUILD)) AILog.Info("road works: " + AIError.GetLastErrorString());
		}
		this.Sleep(500);
	}
}

/* Fleet 18: tram depots in all four directions round a small ring, with trams on it. Needs a NewGRF with trams. */
function SlopYard::Trams(at)
{
	local type = null;
	foreach (r, _ in AIRoadTypeList(AIRoad.ROADTRAMTYPES_TRAM)) type = r;
	if (type == null) { AILog.Error("no trams"); return; }
	AIRoad.SetCurrentRoadType(type);
	local ring = [[0, 0], [5, 0], [5, 5], [0, 5]];
	for (local i = 0; i < 4; i++) {
		local a = ring[i], b = ring[(i + 1) % 4];
		if (!AIRoad.BuildRoad(at(a[0], a[1]), at(b[0], b[1]))) AILog.Info("road: " + AIError.GetLastErrorString());
	}
	local depots = [];
	foreach (d in [[2, 1, 2, 0], [4, 3, 5, 3], [3, 4, 3, 5], [1, 2, 0, 2], [2, -1, 2, 0], [6, 3, 5, 3], [3, 6, 3, 5], [-1, 2, 0, 2]]) {
		local depot = at(d[0], d[1]), front = at(d[2], d[3]);
		if (!AIRoad.BuildRoadDepot(depot, front)) AILog.Info("depot: " + AIError.GetLastErrorString());
		AIRoad.BuildRoad(depot, front);
		depots.append(depot);
	}
	AIRoad.BuildDriveThroughRoadStation(at(4, 0), at(5, 0), AIRoad.ROADVEHTYPE_BUS, AIStation.STATION_NEW);
	AIRoad.BuildDriveThroughRoadStation(at(1, 5), at(0, 5), AIRoad.ROADVEHTYPE_BUS, AIStation.STATION_NEW);
	foreach (depot in depots) foreach (e, _ in AIEngineList(AIVehicle.VT_ROAD)) {
		if (AIEngine.GetRoadType(e) != type) continue;
		local v = AIVehicle.BuildVehicle(depot, e);
		if (!AIVehicle.IsValidVehicle(v)) { AILog.Info("tram: " + AIError.GetLastErrorString()); break; }
		AIOrder.AppendOrder(v, at(4, 0), AIOrder.OF_NONE);
		AIOrder.AppendOrder(v, at(1, 5), AIOrder.OF_NONE);
		AIVehicle.StartStopVehicle(v);
		break;
	}
	AILog.Info("trams ready");
	while (true) this.Sleep(1000);
}

function SlopYard::Start()
{
	AICompany.SetPrimaryLiveryColour(AICompany.LS_DEFAULT, this.GetSetting("colour"));
	AICompany.SetLoanAmount(AICompany.GetMaxLoanAmount());
	AIRoad.SetCurrentRoadType(AIRoad.ROADTYPE_ROAD);
	local ox = 28, oy = 28; // the game opens on the middle of the 64x64 map
	local at = function (x, y) : (ox, oy) { return AIMap.GetTileIndex(ox + x, oy + y); };
	local road = function (a, b) { if (!AIRoad.BuildRoad(a, b)) AILog.Info("road: " + AIError.GetLastErrorString()); };

	if (this.GetSetting("fleet") == 13) while (true) this.Sleep(1000);  // the city is made by the game script
	if (this.GetSetting("fleet") == 17) this.RoadWorks();
	for (local x = -5; x < 11; x++) for (local y = -3; y < 15; y++) AITile.DemolishTile(at(x, y));
	if (this.GetSetting("fleet") == 16) this.Waterside(at);
	if (this.GetSetting("fleet") == 18) this.Trams(at);
	if (this.GetSetting("fleet") == 8) this.Ships(at);
	if (this.GetSetting("fleet") == 9) this.Planes(at);
	if (this.GetSetting("fleet") >= 14) this.Signals(at);
	if (this.GetSetting("fleet") >= 10) this.Airports(at);
	if (this.GetSetting("fleet") >= 5) {
		this.Trains(at, this.GetSetting("fleet"));
		return;
	}
	/* Staircase from (0,0) to (7,7), one tile per step. */
	for (local i = 0; i < 7; i++) {
		road(at(i, i), at(i + 1, i));
		road(at(i + 1, i), at(i + 1, i + 1));
	}
	/* Square round it, so that there are long straights both ways. */
	road(at(0, 0), at(0, 7));
	road(at(0, 7), at(7, 7));
	/* A stop on each long straight, and one beyond each end of the staircase. */
	AIRoad.BuildDriveThroughRoadStation(at(0, 4), at(0, 5), AIRoad.ROADVEHTYPE_TRUCK, AIStation.STATION_NEW);
	AIRoad.BuildDriveThroughRoadStation(at(4, 7), at(5, 7), AIRoad.ROADVEHTYPE_TRUCK, AIStation.STATION_NEW);
	road(at(7, 7), at(9, 7));
	road(at(0, 0), at(-2, 0));
	AIRoad.BuildDriveThroughRoadStation(at(8, 7), at(9, 7), AIRoad.ROADVEHTYPE_TRUCK, AIStation.STATION_NEW);
	AIRoad.BuildDriveThroughRoadStation(at(-1, 0), at(-2, 0), AIRoad.ROADVEHTYPE_TRUCK, AIStation.STATION_NEW);
	/* A second staircase, along the other diagonal, with a stop at its end. */
	for (local i = 0; i < 4; i++) {
		road(at(-i, 7 + i), at(-i, 8 + i));
		road(at(-i, 8 + i), at(-i - 1, 8 + i));
	}
	road(at(-4, 11), at(-4, 13));
	AIRoad.BuildDriveThroughRoadStation(at(-4, 12), at(-4, 13), AIRoad.ROADVEHTYPE_TRUCK, AIStation.STATION_NEW);
	AIRoad.BuildRoadDepot(at(1, 6), at(0, 6));
	road(at(1, 6), at(0, 6));

	local fleet = this.GetSetting("fleet");
	if (fleet > 0) {
		this.Parade(at(1, 6), fleet);
		return;
	}
	local names = ["Uhl Coal", "Balogh Coal"];
	local engines = [];
	foreach (name in names) {
		foreach (e, _ in AIEngineList(AIVehicle.VT_ROAD)) {
			if (AIEngine.GetName(e).find(name) != null) engines.append(e);
		}
	}
	AILog.Info("engines found: " + engines.len());
	foreach (e in engines) AILog.Info(AIEngine.GetName(e));
	local stops = [at(-1, 0), at(8, 7), at(-4, 12), at(4, 7), at(-1, 0), at(-4, 12), at(0, 4)];
	for (local n = 0; n < 20; n++) {
		local v = AIVehicle.BuildVehicle(at(1, 6), engines[n % 4 == 3 ? engines.len() - 1 : 0]);
		if (!AIVehicle.IsValidVehicle(v)) { AILog.Error("vehicle: " + AIError.GetLastErrorString()); continue; }
		foreach (s in stops) AIOrder.AppendOrder(v, s, AIOrder.OF_NONE);
		AIOrder.SkipToOrder(v, n % stops.len());
		AIVehicle.StartStopVehicle(v);
		this.Sleep(25);
	}
	local list = AIVehicleList();
	list.Valuate(AIVehicle.IsInDepot);
	list.KeepValue(0);
	AILog.Info("yard ready, lorries on the road: " + list.Count());
	while (true) this.Sleep(1000);
}
