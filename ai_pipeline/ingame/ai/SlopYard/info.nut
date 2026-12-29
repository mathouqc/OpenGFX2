class SlopYard extends AIInfo {
	function GetAuthor()      { return "SLOPenGFX"; }
	function GetName()        { return "SlopYard"; }
	function GetDescription() { return "Builds a small road circuit and fills it with lorries, for sprite screenshots"; }
	function GetVersion()     { return 1; }
	function GetDate()        { return "2026-12-24"; }
	function CreateInstance() { return "SlopYard"; }
	function GetShortName()   { return "SLPY"; }
	function GetAPIVersion()  { return "15"; }
	function GetSettings() {
		AddSetting({name = "colour", description = "Company colour", default_value = 0, min_value = 0, max_value = 15, flags = CONFIG_NONE});
		AddSetting({name = "fleet", description = "0 coal lorries, 1-3 one lorry generation, 4 buses, 5 rail, 6 monorail, 7 maglev, 8 ships, 9 aircraft, 10 to 12 airports, 13 nothing, 14 and 15 signals, 16 waterside, 17 road works, 18 trams", default_value = 0, min_value = 0, max_value = 18, flags = CONFIG_NONE});
	}
}
RegisterAI(SlopYard());
