using System;
using System.IO;
using System.Linq;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;

namespace SocRlBridge.Protocol
{
    internal sealed class BridgeRequest
    {
        private const int MaxJsonDepth = 64;
        private const int MaxJsonTokens = 100000;
        private const int MaxJsonNumberCharacters = 128;

        private static readonly string[] EnvelopeFields =
        {
            "protocol",
            "id",
            "method",
            "params"
        };

        public string protocol { get; set; }
        public string id { get; set; }
        public string method { get; set; }
        public JObject @params { get; set; }

        public static bool TryParseStrict(
            string json,
            out BridgeRequest request,
            out string responseId,
            out string error)
        {
            request = null;
            responseId = null;
            error = null;

            if (json == null || HasOverlongJsonNumberToken(json))
            {
                error = "Request must be valid bounded JSON.";
                return false;
            }

            JToken decoded;
            try
            {
                using (var source = new StringReader(json))
                using (var reader = new BoundedJsonTextReader(source))
                {
                    decoded = JToken.Load(
                        reader,
                        new JsonLoadSettings
                        {
                            DuplicatePropertyNameHandling =
                                DuplicatePropertyNameHandling.Error
                        });
                    if (reader.Read())
                    {
                        throw new JsonReaderException(
                            "Request must contain exactly one JSON value.");
                    }
                }
            }
            catch (JsonException)
            {
                error = "Request must be valid JSON.";
                return false;
            }

            if (!(decoded is JObject envelope))
            {
                error = "Request must be a JSON object.";
                return false;
            }

            var idToken = envelope["id"];
            if (idToken?.Type == JTokenType.String)
            {
                var candidateId = idToken.Value<string>();
                if (!string.IsNullOrWhiteSpace(candidateId)) responseId = candidateId;
            }

            var missing = EnvelopeFields
                .Where(field => envelope.Property(field, StringComparison.Ordinal) == null)
                .OrderBy(field => field, StringComparer.Ordinal)
                .ToArray();
            var unsupported = envelope.Properties()
                .Select(property => property.Name)
                .Where(field => !EnvelopeFields.Contains(field, StringComparer.Ordinal))
                .OrderBy(field => field, StringComparer.Ordinal)
                .ToArray();
            if (missing.Length != 0 || unsupported.Length != 0)
            {
                error = "Request envelope fields are invalid; missing=[" +
                        string.Join(",", missing) + "]; unsupported=[" +
                        string.Join(",", unsupported) + "].";
                return false;
            }

            foreach (var field in new[] { "protocol", "id", "method" })
            {
                var token = envelope[field];
                if (token.Type != JTokenType.String ||
                    string.IsNullOrWhiteSpace(token.Value<string>()))
                {
                    error = "Request field '" + field + "' must be a non-empty string.";
                    return false;
                }
            }

            if (!(envelope["params"] is JObject parameters))
            {
                error = "Request field 'params' must be a JSON object.";
                return false;
            }

            request = new BridgeRequest
            {
                protocol = envelope["protocol"].Value<string>(),
                id = envelope["id"].Value<string>(),
                method = envelope["method"].Value<string>(),
                @params = parameters
            };
            responseId = request.id;
            return true;
        }

        private static bool HasOverlongJsonNumberToken(string json)
        {
            var inString = false;
            var escaped = false;
            var numberCharacters = 0;
            foreach (var character in json)
            {
                if (inString)
                {
                    if (escaped)
                        escaped = false;
                    else if (character == '\\')
                        escaped = true;
                    else if (character == '"')
                        inString = false;
                    continue;
                }

                if (character == '"')
                {
                    inString = true;
                    numberCharacters = 0;
                    continue;
                }
                if (numberCharacters == 0)
                {
                    if (character == '-' || (character >= '0' && character <= '9'))
                        numberCharacters = 1;
                }
                else if ((character >= '0' && character <= '9') ||
                         character == '.' || character == 'e' || character == 'E' ||
                         character == '+' || character == '-')
                {
                    numberCharacters++;
                }
                else
                {
                    numberCharacters = 0;
                }
                if (numberCharacters > MaxJsonNumberCharacters) return true;
            }
            return false;
        }

        private sealed class BoundedJsonTextReader : JsonTextReader
        {
            private int _tokenCount;

            public BoundedJsonTextReader(TextReader reader)
                : base(reader)
            {
                MaxDepth = MaxJsonDepth;
                DateParseHandling = DateParseHandling.None;
                FloatParseHandling = FloatParseHandling.Decimal;
            }

            public override bool Read()
            {
                var available = base.Read();
                if (available && ++_tokenCount > MaxJsonTokens)
                    throw new JsonReaderException(
                        "Request JSON contains too many tokens.");
                return available;
            }
        }

        public static string ValidationError(BridgeRequest request)
        {
            if (request == null) return "Request must not be null.";
            if (string.IsNullOrWhiteSpace(request.protocol))
                return "Request field 'protocol' must be a non-empty string.";
            if (string.IsNullOrWhiteSpace(request.id))
                return "Request field 'id' must be a non-empty string.";
            if (string.IsNullOrWhiteSpace(request.method))
                return "Request field 'method' must be a non-empty string.";
            if (request.@params == null)
                return "Request field 'params' must be a JSON object.";
            return null;
        }
    }
}
