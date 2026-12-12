    static string Digest(object state)
    {
        using (var hash = System.Security.Cryptography.SHA256.Create())
            return BitConverter.ToString(hash.ComputeHash(Encoding.UTF8.GetBytes(
                Newtonsoft.Json.JsonConvert.SerializeObject(state)))).Replace("-", "").ToLowerInvariant();
    }
