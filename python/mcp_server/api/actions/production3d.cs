    const string Model = "Eplan.EplApi.DataModel.";
    const string E3 = Model + "E3D.";
    static void Preview(string path, string op, bool apply, string token, Dictionary<string,object> r, params object[] state)
    {
        string current = Digest(new object[] { path, op, state });
        r["preview_token"] = current;
        r["preview"] = !apply;
        if (apply && token != current) throw new Exception("Stale preview or changed input. Preview again.");
    }
    static string FileHash(string file)
    {
        using (var hash = System.Security.Cryptography.SHA256.Create())
        using (var stream = File.OpenRead(file))
            return BitConverter.ToString(hash.ComputeHash(stream)).Replace("-","").ToLowerInvariant();
    }
    static void ImportStep(object project, string path, bool apply, string token, Dictionary<string,object> r, string file)
    {
        var old = Ids(Seq(project,"InstallationSpaces"));
        if (!File.Exists(file) || new FileInfo(file).Length == 0) throw new Exception("STEP missing or empty.");
        string sha = FileHash(file);
        r["step_path"] = file;
        r["sha256"] = sha;
        Preview(path,"step",apply,token,r,file,sha,old);
        if (!apply) return;
        using (var service = (IDisposable)Activator.CreateInstance(FindType("Eplan.EplApi.HEServices.Import3D")))
        {
            var mi = RequireMethod(service.GetType(),"STEP",new string[]{"Project","String"},false);
            r["write_attempted"] = true;
            string sid = Id(Call(mi,service,new object[] {project,file}));
            if (sid == null || old.Contains(sid)) throw new Exception("No new installation space returned.");
            r["space_id"] = sid;
            object space = Space(project,sid);
            r["name"] = PropText(space,"Name");
            var roots = Ids(Seq(space,"Children"));
            r["object_ids"] = roots;
            if (roots.Count == 0 || sha != FileHash(file)) throw new Exception("Empty space or input changed. Inspect import.");
        }
    }
    static void SaveMacro(object project, string path, bool apply, string token, Dictionary<string,object> r,
                          string sid, string[] ids, string file, int variant)
    {
        if (File.Exists(file) || Directory.Exists(file) || !Directory.Exists(Path.GetDirectoryName(file)))
            throw new Exception("Use a new macro filename in an existing directory.");
        var all = new Dictionary<string,object>();
        foreach (object item in InSpace(project,sid)) all.Add(Id(item),item);
        foreach (object root in Seq(Space(project,sid),"Children")) all[Id(root)] = root;
        var selection = Array.CreateInstance(FindType(E3+"Placement3D"),ids.Length);
        var info = new List<object>();
        for (int i=0;i<ids.Length;i++)
        {
            object item = SingleId(all.Values,ids[i]);
            selection.SetValue(item,i);
            info.Add(new { id=ids[i], name=PropText(item,"Name"), xyz=Origin(item),
                transform=PropText(item,"AbsoluteTransformation"), children=Ids(Opt(item,"Children")) });
        }
        r["macro_path"] = file;
        r["objects"] = info;
        Preview(path,"macro",apply,token,r,sid,info,file,variant);
        if (!apply) return;
        string temp = Path.Combine(Path.GetDirectoryName(file),"mcp_"+Guid.NewGuid().ToString("N")+".ema");
        try
        {
            using (var macro = (IDisposable)Activator.CreateInstance(FindType(Model+"MasterData.WindowMacro")))
            {
                var mi = RequireMethod(macro.GetType(),"Create",new string[]{"String","Int32","Placement3D[]","Boolean","MultiLangString"},false);
                Call(mi,macro,new object[]{temp,variant,selection,true,null});
            }
            if (!File.Exists(temp) || new FileInfo(temp).Length == 0) throw new Exception("No macro data written.");
            File.Move(temp,file);
            r["bytes"] = new FileInfo(file).Length;
            r["sha256"] = FileHash(file);
        }
        finally { if (File.Exists(temp)) File.Delete(temp); }
    }
    static void PlacePart(object project, string path, bool apply, string token, Dictionary<string,object> r,
                          string sid, string nr, string variant, double[] xyz, string parentId, int macro)
    {
        object parent = parentId == "" ? Space(project,sid) : SingleId(InSpace(project,sid),parentId);
        var occupants = new List<string>();
        foreach (object v in InSpace(project,sid))
        {
            if (!Near(Origin(v),xyz)) continue;
            occupants.Add(Id(v));
            IEnumerable articles = Opt(v,"ArticleReferences") as IEnumerable;
            if (articles != null) foreach (object a in articles)
                if (PropText(a,"PartNr")==nr && PropText(a,"VariantNr")==variant)
                    throw new Exception("Already placed at this origin: "+Id(v));
        }
        r["same_origin_ids"] = occupants;
        r["space_id"] = sid;
        r["part_number"] = nr;
        r["variant"] = variant;
        r["xyz"] = xyz;
        r["parent_id"] = Id(parent);
        using (var db = new Eplan.EplApi.MasterData.MDPartsManagement().OpenDatabase())
        {
            var part = db.GetPart(nr,variant);
            if (part == null || part.PartNr != nr || part.Variant != variant) throw new Exception("Exact part variant missing in selected DB.");
            string file = PropText(part.Properties,"ARTICLE_MACRO");
            string hash = null;
            if (!String.IsNullOrEmpty(file))
            {
                file = PathMap.SubstitutePath(file);
                if (!File.Exists(file)) throw new Exception("Missing graphical macro: "+file);
                hash = FileHash(file);
            }
            var size = new string[] {PropText(part.Properties,"ARTICLE_WIDTH"),PropText(part.Properties,"ARTICLE_HEIGHT"),PropText(part.Properties,"ARTICLE_DEPTH")};
            r["macro_file"] = file;
            r["dimensions_mm"] = size;
            Preview(path,"place",apply,token,r,sid,nr,variant,xyz,Id(parent),Origin(parent),macro,db.ID,file,hash,size,occupants);
        }
        if (!apply) return;
        LockItem(parent);
        var create = RequireMethod(FindType(E3+"Component"),"Create",new string[]{"Project","Placement3D","String","String","Int32",""},true);
        var extra = (IList)Activator.CreateInstance(create.GetParameters()[5].ParameterType);
        r["write_attempted"] = true;
        object main = Call(create,null,new object[]{project,parent,nr,variant,macro,extra});
        if (main == null) throw new Exception("Component.Create returned null. Check project articles and graphical macro.");
        string oid = Id(main);
        r["object_id"] = oid;
        r["additional_ids"] = Ids(extra);
        double[] start = Origin(main);
        var delta = new object[]{xyz[0]-start[0],xyz[1]-start[1],xyz[2]-start[2]};
        Call(RequireMethod(main.GetType(),"Move",new string[]{"Double","Double","Double"},false),main,delta);
        // Children follow their parent. Move independent siblings from a multi-object macro once.
        foreach (object sibling in extra)
            if (Id(sibling)!=oid && Id(Opt(sibling,"Parent"))==Id(parent))
                Call(RequireMethod(sibling.GetType(),"Move",new string[]{"Double","Double","Double"},false),sibling,delta);
        object saved = SingleId(InSpace(project,sid),oid);
        bool ok = false;
        foreach (object a in Seq(saved,"ArticleReferences"))
            if (PropText(a,"PartNr")==nr && PropText(a,"VariantNr")==variant) ok = true;
        r["after"] = Origin(saved);
        r["actual_parent"] = Id(Opt(saved,"Parent"));
        if (!ok || !Near(Origin(saved),xyz) || Id(Opt(saved,"Parent"))!=Id(parent))
            throw new Exception("Placement readback mismatch. Inspect object before retrying.");
    }

    static object Segment(object v)
    {
        return new { id=Id(v), name=PropText(v,"Name"), parent_id=Id(Opt(v,"Parent")),
            transform=PropText(v,"AbsoluteTransformation"), start=XYZ(Read(v,"StartVertex"),""),
            end=XYZ(Read(v,"EndVertex"),""), length=Opt(v,"GeometricalLength"),
            fill=Opt(v,"FillingDegree"), route_ids=Ids(Opt(v,"RoutedConnections")) };
    }
    static IEnumerable Segments(object project, string sid)
    {
        Type type = FindType(E3+"RoutingSegment");
        foreach (object item in InSpace(project,sid))
            if (type.IsInstanceOfType(item)) yield return item;
    }
    static void Network(object project, string sid, Window rows)
    {
        foreach (object item in Segments(project,sid))
            if (rows.Take()) rows.Add(Segment(item));
    }
    static object RouteState(object c)
    {
        var pts = new List<double[]>();
        var points = Opt(c,"RoutePoints") as IEnumerable;
        if (points != null) foreach (object p in points) pts.Add(XYZ(p,""));
        return new { id=Id(c), mark=P(c,Designation), routed=Read(c,"IsRouted"), type=PropText(c,"RoutingType"),
            start=RouteEnd(c,"Start"), end=RouteEnd(c,"End"), nodes=Ids(Opt(c,"RouteNodes")),
            length=P(c,"CONNECTION_WIRELENGTH"), points=pts };
    }
    static List<object> SelectObjects(IEnumerable all, string[] ids)
    {
        var requested = new HashSet<string>(ids);
        var hits = new Dictionary<string,object>();
        foreach (object item in all)
        {
            string key = Id(item);
            if (requested.Contains(key)) hits.Add(key,item);
        }
        var selected = new List<object>();
        foreach (string id in ids)
        {
            if (!hits.ContainsKey(id)) throw new Exception("Object not found in scope: "+id);
            selected.Add(hits[id]);
        }
        return selected;
    }
    static string EndKey(object c)
    {
        return Digest(new object[]{Id(Read(c,"StartObject")),Id(Read(c,"EndObject")),
            Opt(c,"StartIndex"),Opt(c,"EndIndex"),P(c,Designation) ?? ""});
    }
    static void RouteSelected(object project, string path, bool apply, string token, Dictionary<string,object> r,
                              string sid, string[] ids, bool initial, string mode, string[] segmentIds)
    {
        object space = Space(project,sid);
        if (initial && Ids(Seq(project,"InstallationSpaces")).Count != 1)
            throw new Exception("Initial routing requires exactly one installation space.");
        var chosen = SelectObjects(initial ? Wires(project,"",false) : Seq(space,"Connection3Ds"),ids);
        var before = new List<object>();
        var keys = new List<string>();
        Type route = FindType(E3+"Connection3D");
        var pack = (IList)Activator.CreateInstance(typeof(List<>).MakeGenericType(initial ? FindType(Model+"StorableObject") : route));
        foreach (object c in chosen)
        {
            if (initial)
            {
                if (Read(c,"Connection3D") != null) throw new Exception("Already linked. Use route_ids for "+Id(c));
                if (Opt(c,"StartSymbolReference")==null || Opt(c,"EndSymbolReference")==null)
                    throw new Exception("Incomplete schematic endpoints: "+Id(c));
                before.Add(new { connection_id=Id(c), mark=P(c,Designation), start=WireEnd(c,"Start"), end=WireEnd(c,"End") });
                keys.Add(P(c,Designation) ?? "");
            }
            else
            {
                before.Add(RouteState(c));
                keys.Add(EndKey(c));
            }
            pack.Add(c);
        }
        var network = new List<object>();
        Array segments = null;
        if (mode=="network")
        {
            var edges = new List<object>();
            foreach (object edge in Segments(project,sid)) edges.Add(edge);
            if (edges.Count==0) throw new Exception("No routing segments in space.");
            if (segmentIds!=null)
            {
                edges = SelectObjects(edges,segmentIds);
                segments = Array.CreateInstance(FindType(E3+"RoutingSegment"),edges.Count);
                for (int i=0;i<edges.Count;i++) segments.SetValue(edges[i],i);
            }
            foreach (object edge in edges) network.Add(Segment(edge));
        }
        // Preset segments use EPLAN's manual routing with free leads to the selected path.
        string expected = mode=="network" && segments==null ? "RoutingWithNetwork" : "RoutingWithoutNetwork";
        r["mode"] = segments==null ? mode : "manual";
        r["requested_routing_type"] = expected;
        r["space_id"] = sid;
        r["before"] = before;
        r["segment_ids"] = segmentIds;
        Preview(path,"route",apply,token,r,sid,ids,initial,mode,segmentIds,network,before,keys);
        if (!apply) return;
        LockItem(space);
        using (var svc = (IDisposable)Activator.CreateInstance(FindType("Eplan.EplApi.HEServices.ConnectionService3D")))
        {
            r["write_attempted"] = true;
            if (segments!=null)
            {
                var mi = RequireMethod(svc.GetType(),"RouteConnection",new string[]{"Connection3D","RoutingSegment[]"},false);
                if (PropText(chosen[0],"RoutingType")!=expected)
                {
                    var set = RequireMethod(svc.GetType(),"SetRoutingType",new string[]{"RoutingType","Connection3D[]"},false);
                    Array one = Array.CreateInstance(route,1);
                    one.SetValue(chosen[0],0);
                    Call(set,svc,new object[]{Enum.Parse(set.GetParameters()[0].ParameterType,expected),one});
                }
                r["returned_segments"] = Ids(Call(mi,svc,new object[]{chosen[0],segments}));
            }
            else
            {
                Type kind = RequireReadable(route,"RoutingType").PropertyType;
                var types = initial ? new Type[]{pack.GetType()} : new Type[]{pack.GetType(),kind};
                MethodInfo mi = svc.GetType().GetMethod("RouteConnections",types);
                if (mi==null) throw new Exception("Selected routing API unavailable.");
                Call(mi,svc,initial ? new object[]{pack} : new object[]{pack,Enum.Parse(kind,expected)});
            }
        }
        var after = new List<object>();
        r["after"] = after;
        var failed = new List<string>();
        r["unverified_ids"] = failed;
        var routes = new List<object>();
        foreach (object v in Seq(Space(project,sid),"Connection3Ds")) routes.Add(v);
        if (initial) chosen = SelectObjects(Wires(project,"",false),ids);
        for (int i=0;i<ids.Length;i++)
        {
            string rid = initial ? Id(Read(chosen[i],"Connection3D")) : ids[i];
            if (rid==null) { failed.Add(ids[i]); continue; }
            object c = SingleId(routes,rid);
            after.Add(RouteState(c));
            bool ok = (bool)Read(c,"IsRouted") && PropText(c,"RoutingType")==expected &&
                Ids(Opt(c,"RouteNodes")).Count>0 && !String.IsNullOrWhiteSpace(P(c,"CONNECTION_WIRELENGTH")) &&
                (initial ? (P(c,Designation) ?? "")==keys[i] : EndKey(c)==keys[i]);
            if (segmentIds!=null)
            {
                var nodes = Ids(Read(c,"RouteNodes"));
                // RouteNodes may contain a duct ID instead of its embedded segment ID.
                // Require membership on the actual segment, then verify order in the route.
                int prev = -1;
                string previousNode = null;
                foreach (object edge in SelectObjects(Segments(project,sid),segmentIds))
                {
                    if (!Ids(Read(edge,"RoutedConnections")).Contains(rid)) ok=false;
                    string node = Id(edge);
                    if (!nodes.Contains(node)) node = Id(Opt(edge,"Parent"));
                    if (node==previousNode) continue;
                    int j = nodes.IndexOf(node,prev+1);
                    if (j<0) { ok=false; break; }
                    prev=j;
                    previousNode=node;
                }
            }
            if (!ok) failed.Add(ids[i]);
        }
        if (failed.Count>0) throw new Exception("Routing incomplete or changed endpoints, mark or path. Inspect after before retrying.");
    }

    static void AddSegment(object project, string path, bool apply, string token, Dictionary<string,object> r,
                           string sid, double[] start, double[] end)
    {
        object space = Space(project,sid);
        var existing = new List<string>();
        foreach (object seg in Segments(project,sid))
        {
            existing.Add(Id(seg));
            if (Id(Opt(seg,"Parent"))!=sid) continue;
            var a = XYZ(Read(seg,"StartVertex"),"");
            var b = XYZ(Read(seg,"EndVertex"),"");
            if ((Near(a,start) && Near(b,end)) || (Near(a,end) && Near(b,start)))
                throw new Exception("Segment already exists: "+Id(seg));
        }
        r["start"] = start;
        r["end"] = end;
        r["space_id"] = sid;
        Preview(path,"edge",apply,token,r,sid,start,end,existing);
        if (!apply) return;
        LockItem(space);
        object edge = Activator.CreateInstance(FindType(E3+"RoutingSegment"));
        Type type = edge.GetType();
        var first = RequireWritable(type,"StartVertex");
        var last = RequireWritable(type,"EndVertex");
        object p = Activator.CreateInstance(first.PropertyType,start[0],start[1],start[2]);
        object q = Activator.CreateInstance(last.PropertyType,end[0],end[1],end[2]);
        r["write_attempted"] = true;
        Call(RequireMethod(type,"Create",new string[]{"InstallationSpace"},false),edge,new object[]{space});
        r["segment_id"] = Id(edge);
        first.SetValue(edge,p,null);
        last.SetValue(edge,q,null);
        object saved = SingleId(Segments(project,sid),Id(edge));
        r["after"] = Segment(saved);
        if (!Near(XYZ(Read(saved,"StartVertex"),""),start) || !Near(XYZ(Read(saved,"EndVertex"),""),end))
            throw new Exception("Segment readback mismatch.");
    }
    static object RequirePort(object item, int index)
    {
        object pin = null;
        foreach (object port in Seq(item,"ConnectionPointPositions"))
            if (Convert.ToInt32(Read(port,"Index"))==index)
            {
                if (pin!=null) throw new Exception("Ambiguous pin index.");
                pin=port;
            }
        if (pin==null) throw new Exception("No such pin on placement "+Id(item));
        return new {id=Id(item), tag=PropText(item,"Name"), xyz=Origin(item), port=Port(pin)};
    }
    static bool Ends(object c, string a, int i, string b, int j)
    {
        return Id(Read(c,"StartObject"))==a && Id(Read(c,"EndObject"))==b &&
               Convert.ToInt32(Read(c,"StartIndex"))==i && Convert.ToInt32(Read(c,"EndIndex"))==j;
    }
    static void ConnectPorts(object project, string path, bool apply, string token, Dictionary<string,object> r,
                             string sid, string a, int i, string b, int j)
    {
        object space = Space(project,sid);
        var parts = SelectObjects(InSpace(project,sid),new string[]{a,b});
        r["start"] = RequirePort(parts[0],i);
        r["end"] = RequirePort(parts[1],j);
        r["space_id"] = sid;
        foreach (object wire in Seq(space,"Connection3Ds"))
            if (Ends(wire,a,i,b,j) || Ends(wire,b,j,a,i)) throw new Exception("Existing connection: "+Id(wire));
        Preview(path,"connect",apply,token,r,sid,r["start"],r["end"]);
        if (!apply) return;
        LockItem(space);
        object c = Activator.CreateInstance(FindType(E3+"Connection3D"));
        var create = RequireMethod(c.GetType(),"Create",new string[]{"Placement3D","Int16","Placement3D","Int16"},false);
        r["write_attempted"] = true;
        Call(create,c,new object[]{parts[0],(short)i,parts[1],(short)j});
        r["route_id"] = Id(c);
        object saved = SingleId(Seq(Space(project,sid),"Connection3Ds"),Id(c));
        r["after"] = RouteState(saved);
        if (!Ends(saved,a,i,b,j)) throw new Exception("3D connection readback mismatch.");
    }
