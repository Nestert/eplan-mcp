    static string FileRef(string path)
    {
        return String.IsNullOrWhiteSpace(path) ? "" : PathMap.SubstitutePath(path);
    }
    static Dictionary<string,string> Values(MDPart part, Dictionary<string,string> fields)
    {
        var values = new Dictionary<string,string>();
        foreach (var field in fields)
        {
            object prop = part == null ? null : RequireReadable(part.Properties.GetType(),field.Value)
                .GetValue(part.Properties,null);
            values[field.Key] = prop == null || (bool?)TryRead(prop,"IsEmpty",null) == true
                ? "" : (SafeText(prop) ?? "");
        }
        return values;
    }
    static bool SameField(string actual, object expected)
    {
        if (expected is double)
        {
            double v;
            return Double.TryParse(actual.Replace(',', '.'),System.Globalization.NumberStyles.Float,
                System.Globalization.CultureInfo.InvariantCulture,out v) && Math.Abs(v-(double)expected)<0.000001;
        }
        return actual == "??_??@" + expected + ";" || String.Equals(actual, (string)expected, StringComparison.Ordinal);
    }
    static void CheckValues(MDPart part, Dictionary<string,string> fields, Dictionary<string,object> changes)
    {
        if (part == null) throw new Exception("Part not found after write.");
        var values = Values(part,fields);
        foreach (var pair in changes)
            if (!SameField(values[pair.Key],pair.Value))
                throw new Exception("Readback mismatch for " + pair.Key + ": " + values[pair.Key]);
    }
    static void Card(string nr, string variant, string file, Dictionary<string,string> fields,
                     Dictionary<string,object> changes, bool apply, string token, Dictionary<string,object> r)
    {
        var manager = new MDPartsManagement();
        if (file.Length > 0 && !File.Exists(file)) throw new Exception("Database file not found.");
        using (var db = file.Length == 0 ? manager.OpenDatabase() : manager.OpenDatabase(file))
        {
            // Never expose a SQL connection string. Bind the preview to the resolved database.
            string database = db.ID;
            if (String.IsNullOrEmpty(database)) throw new Exception("Cannot verify database.");
            bool local = database.IndexOf('|') < 0 && database.IndexOf('=') < 0 && database.EndsWith(".alk",StringComparison.OrdinalIgnoreCase);
            if (local) database = Path.GetFullPath(FileRef(database));
            // In 2026.0.3 ID reports the configured database even for OpenDatabase(file).
            // For an explicit file require the returned name and reject a same-name fallback.
            if (file.Length > 0)
            {
                string expected = Path.GetFileNameWithoutExtension(file);
                if (!String.Equals(db.Name,expected,StringComparison.OrdinalIgnoreCase) ||
                    (local && String.Equals(Path.GetFileNameWithoutExtension(database),expected,StringComparison.OrdinalIgnoreCase)
                     && !String.Equals(database,file,StringComparison.OrdinalIgnoreCase)))
                    throw new Exception("Unexpected or ambiguous parts database.");
                database = Path.GetFullPath(file);
                local = true;
            }
            if (!db.IsOpen || (apply && db.IsReadOnly)) throw new Exception("Database not open or read-only.");
            r["database"] = local ? database : "server";
            r["part_number"] = nr;
            r["variant"] = variant;
            using (var tx = apply ? db.CreateTransaction() : null)
            {
                bool committed = false;
                try
                {
                    MDPart part = db.GetPart(nr,variant);
                    if (part != null && (part.PartNr != nr || part.Variant != variant))
                        throw new Exception("Unexpected spelling or variant. Check the exact part number.");
                    var before = Values(part, fields);
                    r["exists"] = part != null;
                    r["values"] = before;
                    r["macro_file"] = FileRef(before["macro_3d"]);
                    r["macro_exists"] = File.Exists((string)r["macro_file"]);
                    var pins = new List<object>();
                    object pattern = part == null ? null : TryRead(part,"ConnectionPointInfo",null);
                    r["connection_pattern"] = PropText(pattern,"Name");
                    if (pattern != null)
                    {
                        var ports = TryRead(pattern,"ConnectionPointPositions",null) as IEnumerable;
                        if (ports != null) foreach (object pin in ports)
                            pins.Add(new { name = PropText(pin,"Name"), x = TryRead(pin,"X",null),
                                y = TryRead(pin,"Y",null), z = TryRead(pin,"Z",null),
                                direction = PropText(pin,"Direction"), vector = new object[]{TryRead(pin,"XVector",null),TryRead(pin,"YVector",null),TryRead(pin,"ZVector",null)} });
                    }
                    r["ports"] = pins;
                    if (changes.Count > 0)
                    {
                        if (changes.ContainsKey("macro_3d") && (string)changes["macro_3d"] != "" &&
                            !File.Exists(FileRef((string)changes["macro_3d"])))
                            throw new Exception("Graphical macro not found on EPLAN host.");
                        var diff = new Dictionary<string,object>();
                        foreach (var item in changes)
                            if (part == null || !SameField(before[item.Key],item.Value)) diff.Add(item.Key,item.Value);
                        string fingerprint = Digest(new object[] {database,nr,variant,part!=null,before,changes});
                        r["operation"] = part == null ? "create" : diff.Count == 0 ? "unchanged" : "update";
                        r["changes"] = diff;
                        r["preview"] = !apply;
                        r["preview_token"] = fingerprint;
                        if (apply)
                        {
                            if (token != fingerprint) throw new Exception("Stale card, database or requested values. Preview again.");
                            if (part == null) part = db.AddPart(nr,variant);
                            foreach (var pair in diff)
                            {
                                var pv = new MDPropertyValue();
                                if (pair.Value is double) pv.Set((double)pair.Value);
                                else pv.Set((string)pair.Value);
                                RequireWritable(part.Properties.GetType(),fields[pair.Key]).SetValue(part.Properties,pv,null);
                            }
                            CheckValues(part,fields,changes);
                            tx.Commit();
                            committed = true;
                            r["committed"] = true;
                        }
                    }
                }
                finally { if (tx != null && !committed) tx.Rollback(); }
            }
            if (apply)
            {
                MDPart saved = db.GetPart(nr,variant);
                CheckValues(saved,fields,changes);
                r["before"] = r["values"];
                r["values"] = Values(saved,fields);
                r["exists"] = true;
                r["macro_file"] = FileRef(((Dictionary<string,string>)r["values"])["macro_3d"]);
                r["macro_exists"] = File.Exists((string)r["macro_file"]);
            }
            r["success"] = true;
        }
    }
