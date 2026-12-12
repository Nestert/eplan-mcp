    // Compiled inside live._script. Use C# 5 and the common reflection helpers.
    sealed class Window
    {
        int offset, limit, count;
        List<object> items = new List<object>();
        public Window(int start, int size) { offset = start; limit = size; }
        public bool Take() { return ++count > offset && items.Count < limit; }
        public void Add(object row) { items.Add(row); }
        public void Finish(Dictionary<string, object> r)
        {
            r["matched"] = count;
            r["returned"] = items.Count;
            r["offset"] = offset;
            r["items"] = items;
            r["truncated"] = count > offset + items.Count;
            if (count > offset + items.Count) r["next_offset"] = offset + items.Count;
        }
    }

    static object Read(object obj, string field)
    {
        return RequireReadable(obj.GetType(), field).GetValue(obj, null);
    }
    static object Opt(object obj, string field)
    {
        return obj == null ? null : TryRead(obj, field, null);
    }
    static string Id(object obj)
    {
        return obj == null ? null : Convert.ToString(Read(obj, "ObjectIdentifier"));
    }
    static string P(object obj, string key)
    {
        return PropText(Opt(obj, "Properties"), key);
    }
    static IEnumerable Seq(object obj, string field)
    {
        IEnumerable seq = Read(obj, field) as IEnumerable;
        if (seq == null) throw new Exception("Missing collection: " + field);
        return seq;
    }
    static List<string> Ids(object items)
    {
        List<string> ids = new List<string>();
        if (items is IEnumerable) foreach (object item in (IEnumerable)items) ids.Add(Id(item));
        return ids;
    }
    static object SingleId(IEnumerable collection, string id)
    {
        object hit = null;
        foreach (object obj in collection)
        {
            if (obj == null || Id(obj) != id) continue;
            if (hit != null) throw new Exception("Ambiguous object ID: " + id);
            hit = obj;
        }
        if (hit == null) throw new Exception("Object not found: " + id);
        return hit;
    }
    static object Space(object project, string id)
    {
        return SingleId(Seq(project, "InstallationSpaces"), id);
    }
    static void Spaces(object project, Window rows, Dictionary<string, object> result)
    {
        int pages = 0;
        foreach (object p in Seq(project, "Pages")) pages++;
        result["pages"] = pages;
        foreach (object space in Seq(project, "InstallationSpaces"))
        {
            if (!rows.Take()) continue;
            int n = 0;
            foreach (object route in Seq(space, "Connection3Ds")) n++;
            rows.Add(new { id = Id(space), name = PropText(space, "Name"),
                visible_name = PropText(space, "VisibleName"), routes = n });
        }
    }
    static IEnumerable FindAll(object project, string method, string filterName)
    {
        Type ft = FindType("Eplan.EplApi.DataModel.DMObjectsFinder");
        object finder = Activator.CreateInstance(ft, new object[] { project });
        Type filter = FindType("Eplan.EplApi.DataModel." + filterName);
        MethodInfo mi = RequireMethod(ft, method, new string[] { filter.Name }, false);
        IEnumerable values = (IEnumerable)Call(mi, finder, new object[] { Activator.CreateInstance(filter) });
        if (values == null) throw new Exception(method + " returned null");
        return values;
    }
    static IEnumerable InSpace(object project, string sid)
    {
        Space(project, sid);
        foreach (object v in FindAll(project, "GetPlacements3D", "Placements3DFilter"))
            if (v != null && Id(Read(v, "InstallationSpace")) == sid &&
                v.GetType().Name != "InstallationSpace") yield return v;
    }
    static double[] XYZ(object p, string prefix)
    {
        return new double[] { Convert.ToDouble(Read(p, prefix + "X")),
            Convert.ToDouble(Read(p, prefix + "Y")), Convert.ToDouble(Read(p, prefix + "Z")) };
    }
    static double[] Origin(object item) { return XYZ(Read(item, "AbsoluteTransformation"), "Offset"); }
    static object Port(object p)
    {
        if (p == null) return null;
        return new { name = PropText(p, "Name"), index = Opt(p, "Index"), tag = PropText(p, "DeviceTag"),
            position = new object[] { Opt(p,"XPosition"), Opt(p,"YPosition"), Opt(p,"ZPosition") },
            direction = new object[] { Opt(p,"XVector"), Opt(p,"YVector"), Opt(p,"ZVector") },
            category = PropText(p, "ConnectionCategory"), size = PropText(p, "ConnectionSize") };
    }
    static void Placements(object project, string sid, string contains, string oid, bool ports, Window rows)
    {
        foreach (object v in InSpace(project, sid))
        {
            if (oid != "" && Id(v) != oid) continue;
            string name = PropText(v, "Name");
            if (!Matches(name, contains) || !rows.Take()) continue;
            List<string> parts = new List<string>();
            IEnumerable articles = Opt(v, "ArticleReferences") as IEnumerable;
            if (articles != null) foreach (object a in articles) parts.Add(PropText(a, "PartNr"));
            List<object> pins = null;
            if (ports)
            {
                IEnumerable pp = Opt(v, "ConnectionPointPositions") as IEnumerable;
                if (pp != null)
                {
                    pins = new List<object>();
                    foreach (object pin in pp) pins.Add(Port(pin));
                }
            }
            rows.Add(new { id = Id(v), type = v.GetType().Name, parent = Id(Opt(v, "Parent")),
                name = name, xyz = Origin(v), parts = parts, ports = pins });
        }
    }
    static void Views(object project, string sid, string prefix, Window rows)
    {
        Space(project, sid);
        Type vt = FindType("Eplan.EplApi.DataModel.Graphics.ViewPlacement");
        foreach (object pg in Seq(project, "Pages"))
        {
            string name = PropText(pg, "Name");
            if (name == null || !name.StartsWith(prefix, StringComparison.OrdinalIgnoreCase)) continue;
            Queue<object> todo = new Queue<object>();
            foreach (object item in Seq(pg, "AllFirstLevelPlacements")) todo.Enqueue(item);
            HashSet<string> visited = new HashSet<string>();
            while (todo.Count > 0)
            {
                object v = todo.Dequeue();
                if (v == null) continue;
                if (v.GetType().Name == "Group" && visited.Add(Id(v)))
                    foreach (object sub in Seq(v, "SubPlacements")) todo.Enqueue(sub);
                if (!vt.IsInstanceOfType(v) || Id(Read(v, "InstallationSpace")) != sid || !rows.Take()) continue;
                rows.Add(new { id = Id(v), page = name, space_id = sid, direction = PropText(v,"ViewDirection"),
                    scale = PropText(v,"ViewScale"), style = PropText(v,"ViewStyle"), up_to_date = Opt(v,"IsUpToDate"),
                    roots = Ids(Opt(v,"RootElements")), included = Ids(Opt(v,"IncludedElements")),
                    excluded = Ids(Opt(v,"ExcludedElements")) });
            }
        }
    }
    static object RouteEnd(object route, string side)
    {
        return new { id = Id(Opt(route, side + "Object")), port = Port(Opt(route, side + "ConnectionPointPosition")) };
    }
    const string Designation = "CONNECTION_DESIGNATION";
    static void Routes(object project, string sid, string rid, string mark, string node, bool geometry, Window rows)
    {
        foreach (object v in Seq(Space(project, sid), "Connection3Ds"))
        {
            if (rid != "" && Id(v) != rid) continue;
            if (mark != "" && P(v, Designation) != mark) continue;
            List<string> nodes = Ids(Read(v, "RouteNodes"));
            if (node != "" && !nodes.Contains(node)) continue;
            if (!rows.Take()) continue;
            List<double[]> points = null;
            if (geometry)
            {
                points = new List<double[]>();
                foreach (object p in Seq(v, "RoutePoints")) points.Add(XYZ(p, ""));
            }
            rows.Add(new { id = Id(v), mark = P(v, Designation), length = P(v, "CONNECTION_WIRELENGTH"),
                routed = Read(v, "IsRouted"), routing_type = PropText(v, "RoutingType"),
                start = RouteEnd(v,"Start"), end = RouteEnd(v,"End"), nodes = nodes, points = points });
        }
    }
    static IEnumerable Wires(object project, string page, bool exact)
    {
        foreach (object c in FindAll(project, "GetConnections", "ConnectionsFilter"))
        {
            string name = PropText(Opt(c, "Page"), "Name") ?? "";
            if (exact ? name == page : name.StartsWith(page, StringComparison.OrdinalIgnoreCase))
                yield return c;
        }
    }
    static object WireEnd(object c, string side)
    {
        object obj = Opt(c, side + "SymbolReference");
        return new { id = Id(obj), tag = PropText(obj, "Name"), pin = PropText(Opt(c, side + "Pin"), "Designation"),
            index = Opt(c, side + "Index"), page = PropText(Opt(obj,"Page"), "Name") };
    }
    static void Audit(object project, string prefix, string sid, string mark, string status, Window rows,
                      Dictionary<string, object> result)
    {
        HashSet<string> routes = sid == "" ? null : new HashSet<string>(Ids(Seq(Space(project, sid), "Connection3Ds")));
        Dictionary<string, int> counts = new Dictionary<string, int>();
        HashSet<string> linked = new HashSet<string>();
        int total = 0;
        foreach (object c in Wires(project, prefix, false))
        {
            string m = P(c, Designation) ?? "";
            if (mark != "" && m != mark) continue;
            total++;
            object r = Read(c, "Connection3D");
            string rid = Id(r);
            if (rid != null) linked.Add(rid);
            string m3 = r == null ? null : P(r, Designation) ?? "";
            bool? routed = r == null ? (bool?)null : (bool)Read(r, "IsRouted");
            List<string> flags = new List<string>();
            if (r == null) flags.Add("unlinked");
            if (r != null && routes != null && !routes.Contains(rid)) flags.Add("other_space");
            if (routed == false) flags.Add("unrouted");
            if (r != null && m != m3) flags.Add("mark_mismatch");
            if (m == "") flags.Add("unmarked");
            if (flags.Count == 0) flags.Add("ok");
            foreach (string flag in flags) counts[flag] = counts.ContainsKey(flag) ? counts[flag] + 1 : 1;
            if ((status != "" && !flags.Contains(status)) || !rows.Take()) continue;
            rows.Add(new { connection_id = Id(c), page = PropText(Opt(c,"Page"), "Name"), mark = m,
                start = WireEnd(c,"Start"), end = WireEnd(c,"End"), source = P(c,"CONNECTION_SOURCE"),
                destination = P(c,"CONNECTION_DESTINATION"), potential = P(c,"POTENTIAL_NAME"),
                potential_value = P(c,"POTENTIAL_VALUE"), signal = P(c,"POTENTIAL_SIGNAL"),
                section = P(c,"CONNECTION_WIRECROSSSECTION_WITH_UNIT"), color = P(c,"CONNECTION_WIRENUMBER"),
                definition_points = Ids(Opt(c,"ConnectionDefPoints")), route_id = rid, mark_3d = m3,
                routed = routed, flags = flags });
        }
        result["total"] = total;
        result["distinct_routes"] = linked.Count;
        result["counts"] = counts;
    }

    static void LockItem(object v)
    {
        Call(RequireMethod(v.GetType(), "LockObject", new string[0], false), v, new object[0]);
    }
    static string CurrentMark(object c)
    {
        object value = Read(Read(c, "Properties"), Designation);
        if (value == null) return "";
        try { return value.ToString() ?? ""; }
        catch (Exception ex) { if (ex.GetType().Name == "EmptyPropertyException") return ""; throw; }
    }
    static void MarkWire(object project, string page, string id, string expected, string wanted,
                         bool apply, Dictionary<string, object> result)
    {
        object wire = SingleId(Wires(project, page, true), id);
        if (apply) LockItem(wire);
        string before = CurrentMark(wire);
        if (before != expected) throw new Exception("Stale wire designation. Read live_wire_audit again.");
        result["page"] = page;
        result["connection_id"] = id;
        result["before"] = before;
        result["requested"] = wanted;
        result["start"] = WireEnd(wire, "Start");
        result["end"] = WireEnd(wire, "End");
        result["definition_points"] = Ids(Opt(wire, "ConnectionDefPoints"));
        result["preview"] = !apply;
        if (apply && before != wanted)
        {
            result["write_attempted"] = true;
            SetProp(Read(wire, "Properties"), Designation, wanted);
            wire = SingleId(Wires(project, page, true), id);
            string after = CurrentMark(wire);
            result["after"] = after;
            if (after != wanted) throw new Exception("Wire readback mismatch. Inspect the model before retrying.");
        }
        object route = Read(wire, "Connection3D");
        result["route_id"] = Id(route);
        result["mark_3d"] = P(route, Designation);
        result["changed"] = apply && before != wanted;
    }
    static bool Near(double[] v, double[] expected)
    {
        for (int i = 0; i < 3; i++) if (!(Math.Abs(v[i] - expected[i]) <= 0.001)) return false;
        return true;
    }
    static void MoveItem(object project, string sid, string id, double[] expected, double[] wanted,
                         bool apply, Dictionary<string, object> result)
    {
        object item = SingleId(InSpace(project, sid), id);
        if (apply) LockItem(item);
        double[] before = Origin(item);
        if (!Near(before, expected)) throw new Exception("Stale origin. Read live_3d_placements again.");
        result["space_id"] = sid;
        result["object_id"] = id;
        result["name"] = PropText(item, "Name");
        result["parent"] = Id(Opt(item, "Parent"));
        result["type"] = item.GetType().Name;
        result["before"] = before;
        result["requested"] = wanted;
        result["preview"] = !apply;
        if (apply && !Near(before, wanted))
        {
            MethodInfo move = RequireMethod(item.GetType(), "Move", new string[] {"Double","Double","Double"}, false);
            result["write_attempted"] = true;
            Call(move, item, new object[] {wanted[0]-before[0], wanted[1]-before[1], wanted[2]-before[2]});
            double[] after = Origin(SingleId(InSpace(project, sid), id));
            result["after"] = after;
            if (!Near(after, wanted)) throw new Exception("3D readback mismatch. Inspect the model before retrying.");
        }
        result["changed"] = apply && !Near(before, wanted);
    }
