using System;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;

namespace SocRlBridge.Game
{
    /// <summary>
    /// Secret derivation for independent stochastic continuations.
    ///
    /// This helper deliberately knows nothing about EngineState identifiers, state
    /// hashes, request/session handles, wall-clock time, execution order, or live
    /// RNG cursors.  Its only node inputs are an already-owned parent lineage key,
    /// the canonical semantic action, an explicit controller-selected sample-set
    /// coordinate, and the action-local sample index.  Transport request IDs are
    /// deliberately not stochastic coordinates.
    /// </summary>
    internal static class FairStochasticPrf
    {
        internal const string SessionDomain = "combatgod.fair-stochastic/session/v1";
        internal const string NodeDomain = "combatgod.fair-stochastic/node/v1";
        internal const string UnityDomain = "combatgod.fair-stochastic/unity/v1";
        internal const string InstanceSeedDomain =
            "combatgod.fair-stochastic/instance-seed/v1";
        internal const string SystemRandomDomain =
            "combatgod.fair-stochastic/system-random/v1";
        internal const string MathematicsRandomDomain =
            "combatgod.fair-stochastic/mathematics-random/v1";
        internal const string SentinelRetryDomain =
            "combatgod.fair-stochastic/sentinel-retry/v1";
        internal const int KeyBytes = 32;

        private static readonly object SelfTestLock = new object();
        private static bool _selfTestComplete;

        internal static byte[] CreateSealedRootKey()
        {
            EnsureSelfTest();
            var entropy = new byte[KeyBytes];
            try
            {
                using (var generator = RandomNumberGenerator.Create())
                    generator.GetBytes(entropy);
                return DeriveSessionRootKey(entropy);
            }
            finally
            {
                Wipe(entropy);
            }
        }

        internal static byte[] CreateControllerRootKey(byte[] controllerSeed)
        {
            EnsureSelfTest();
            if (controllerSeed == null)
                throw new ArgumentNullException(nameof(controllerSeed));
            if (controllerSeed.Length != KeyBytes)
                throw new ArgumentException(
                    "Controller stochastic seed must contain exactly 32 bytes.",
                    nameof(controllerSeed));

            // Never retain or mutate the transport-owned buffer here.  The RPC
            // boundary wipes that original independently in its own finally block.
            var local = (byte[])controllerSeed.Clone();
            try
            {
                return DeriveSessionRootKey(local);
            }
            finally
            {
                Wipe(local);
            }
        }

        internal static FairStochasticDerivedMaterial DeriveSample(
            byte[] parentLineageKey,
            JObject semanticAction,
            string sampleSetId,
            int sampleIndex)
        {
            EnsureSelfTest();
            RequireKey(parentLineageKey, nameof(parentLineageKey));
            if (semanticAction == null)
                throw new ArgumentNullException(nameof(semanticAction));
            RequireSampleSetId(sampleSetId);
            if (sampleIndex < 0)
                throw new ArgumentOutOfRangeException(
                    nameof(sampleIndex), "sampleIndex must be non-negative.");

            var actionIdentity = CanonicalSemanticAction(semanticAction);
            byte[] sampleSetIdentity = null;
            byte[] nodeInput = null;
            byte[] nodeKey = null;
            byte[] unityInput = null;
            byte[] instanceInput = null;
            byte[] unity = null;
            byte[] instance = null;
            try
            {
                sampleSetIdentity = Utf8(sampleSetId);
                nodeInput = Frames(
                    Utf8(NodeDomain),
                    actionIdentity,
                    sampleSetIdentity,
                    Int32BigEndian(sampleIndex));
                nodeKey = HmacSha256(parentLineageKey, nodeInput);
                unityInput = Frames(Utf8(UnityDomain));
                instanceInput = Frames(Utf8(InstanceSeedDomain));
                unity = HmacSha256(nodeKey, unityInput);
                instance = HmacSha256(nodeKey, instanceInput);
                var result = new FairStochasticDerivedMaterial(
                    nodeKey,
                    unity,
                    instance);
                nodeKey = null; // ownership transferred
                unity = null;
                instance = null;
                return result;
            }
            finally
            {
                Wipe(actionIdentity);
                Wipe(sampleSetIdentity);
                Wipe(nodeInput);
                Wipe(nodeKey);
                Wipe(unityInput);
                Wipe(instanceInput);
                Wipe(unity);
                Wipe(instance);
            }
        }

        /// <summary>
        /// Derive another candidate without modulo/clamp conversion.  The caller's
        /// qualified build-specific sentinel policy decides whether to retry and
        /// how to interpret the resulting bytes.
        /// </summary>
        internal static byte[] DeriveSentinelRetry(
            byte[] nodeKey,
            string channelDomain,
            int retryIndex)
        {
            EnsureSelfTest();
            RequireKey(nodeKey, nameof(nodeKey));
            if (!string.Equals(channelDomain, UnityDomain, StringComparison.Ordinal)
                && !string.Equals(
                    channelDomain, InstanceSeedDomain, StringComparison.Ordinal))
            {
                throw new ArgumentException(
                    "Sentinel retry channel is not part of the /1 contract.",
                    nameof(channelDomain));
            }
            if (retryIndex < 1)
                throw new ArgumentOutOfRangeException(
                    nameof(retryIndex), "retryIndex must be positive.");

            var input = Frames(
                Utf8(SentinelRetryDomain),
                Utf8(channelDomain),
                Int32BigEndian(retryIndex));
            try
            {
                return HmacSha256(nodeKey, input);
            }
            finally
            {
                Wipe(input);
            }
        }

        /// <summary>
        /// Derive a constructor-local seed for a managed RNG reached while one
        /// fair sample is executing.  The source-provided constructor seed is
        /// deliberately not an input: it can contain the hidden EngineState RNG
        /// cursor that competitive search must not read.  The monotonically
        /// consumed channel coordinate is local to the sample scope.
        /// </summary>
        internal static byte[] DeriveRuntimeChannelSeed(
            byte[] nodeKey,
            string channelDomain,
            int constructorIndex)
        {
            EnsureSelfTest();
            RequireKey(nodeKey, nameof(nodeKey));
            if (!string.Equals(
                    channelDomain, SystemRandomDomain, StringComparison.Ordinal) &&
                !string.Equals(
                    channelDomain, MathematicsRandomDomain, StringComparison.Ordinal))
            {
                throw new ArgumentException(
                    "Runtime RNG channel is not part of the /1 contract.",
                    nameof(channelDomain));
            }
            if (constructorIndex < 0)
                throw new ArgumentOutOfRangeException(
                    nameof(constructorIndex),
                    "constructorIndex must be non-negative.");

            var input = Frames(
                Utf8(channelDomain),
                Int32BigEndian(constructorIndex));
            try
            {
                return HmacSha256(nodeKey, input);
            }
            finally
            {
                Wipe(input);
            }
        }

        /// <summary>
        /// Produce a display-label-free, order-stable byte identity.  The caller
        /// still applies the closed action schema before execution; this method is
        /// concerned solely with deterministic PRF identity.
        /// </summary>
        internal static byte[] CanonicalSemanticAction(JObject action)
        {
            if (action == null) throw new ArgumentNullException(nameof(action));
            var clone = (JObject)action.DeepClone();
            clone.Remove("spell");
            clone.Remove("ability");
            var actionType = clone["type"];
            if (actionType == null || actionType.Type != JTokenType.String
                || string.IsNullOrWhiteSpace(actionType.Value<string>()))
            {
                throw new ArgumentException(
                    "A semantic stochastic action requires a non-empty type.",
                    nameof(action));
            }

            using (var stream = new MemoryStream())
            {
                WriteCanonicalToken(stream, clone, "$action");
                return stream.ToArray();
            }
        }

        internal static void Wipe(byte[] value)
        {
            if (value == null) return;
            // Volatile writes prevent the loop itself from being optimized away on
            // the target runtime.  Managed copies made outside this helper remain
            // the responsibility of their owner.
            for (var index = 0; index < value.Length; index++)
                System.Threading.Volatile.Write(ref value[index], (byte)0);
        }

        private static byte[] DeriveSessionRootKey(byte[] entropy)
        {
            RequireKey(entropy, nameof(entropy));
            var salt = Utf8(SessionDomain);
            var info = Frames(Utf8(SessionDomain));
            byte[] pseudoRandomKey = null;
            try
            {
                pseudoRandomKey = HmacSha256(salt, entropy);
                return HkdfExpandSha256(pseudoRandomKey, info, KeyBytes);
            }
            finally
            {
                Wipe(salt);
                Wipe(info);
                Wipe(pseudoRandomKey);
            }
        }

        private static byte[] HmacSha256(byte[] key, byte[] input)
        {
            if (key == null) throw new ArgumentNullException(nameof(key));
            if (input == null) throw new ArgumentNullException(nameof(input));
            using (var hmac = new HMACSHA256(key))
                return hmac.ComputeHash(input);
        }

        private static byte[] HkdfExpandSha256(
            byte[] pseudoRandomKey,
            byte[] info,
            int outputLength)
        {
            if (pseudoRandomKey == null)
                throw new ArgumentNullException(nameof(pseudoRandomKey));
            if (info == null) throw new ArgumentNullException(nameof(info));
            if (outputLength < 1 || outputLength > 255 * KeyBytes)
                throw new ArgumentOutOfRangeException(nameof(outputLength));

            var result = new byte[outputLength];
            byte[] previous = Array.Empty<byte>();
            var offset = 0;
            try
            {
                for (var counter = 1; offset < outputLength; counter++)
                {
                    byte[] input = null;
                    byte[] block = null;
                    try
                    {
                        input = new byte[previous.Length + info.Length + 1];
                        Buffer.BlockCopy(previous, 0, input, 0, previous.Length);
                        Buffer.BlockCopy(info, 0, input, previous.Length, info.Length);
                        input[input.Length - 1] = checked((byte)counter);
                        block = HmacSha256(pseudoRandomKey, input);
                        var count = Math.Min(block.Length, result.Length - offset);
                        Buffer.BlockCopy(block, 0, result, offset, count);
                        offset += count;
                        Wipe(previous);
                        previous = block;
                        block = null;
                    }
                    finally
                    {
                        Wipe(input);
                        Wipe(block);
                    }
                }
                return result;
            }
            catch
            {
                Wipe(result);
                throw;
            }
            finally
            {
                Wipe(previous);
            }
        }

        private static byte[] Frames(params byte[][] values)
        {
            if (values == null) throw new ArgumentNullException(nameof(values));
            var total = 0L;
            foreach (var value in values)
            {
                if (value == null) throw new ArgumentException("Frame value is null.");
                total = checked(total + 4L + value.Length);
            }
            if (total > int.MaxValue)
                throw new ArgumentOutOfRangeException(nameof(values));

            var result = new byte[(int)total];
            var offset = 0;
            foreach (var value in values)
            {
                WriteInt32BigEndian(result, ref offset, value.Length);
                Buffer.BlockCopy(value, 0, result, offset, value.Length);
                offset += value.Length;
            }
            return result;
        }

        private static byte[] Utf8(string value)
        {
            if (value == null) throw new ArgumentNullException(nameof(value));
            return Encoding.UTF8.GetBytes(value);
        }

        private static byte[] Int32BigEndian(int value)
        {
            var result = new byte[4];
            var offset = 0;
            WriteInt32BigEndian(result, ref offset, value);
            return result;
        }

        private static void WriteCanonicalToken(
            Stream output,
            JToken token,
            string path)
        {
            if (token == null) throw new ArgumentNullException(nameof(token));
            switch (token.Type)
            {
                case JTokenType.Object:
                {
                    WriteByte(output, (byte)'o');
                    var properties = ((JObject)token).Properties()
                        .OrderBy(property => property.Name, StringComparer.Ordinal)
                        .ToArray();
                    WriteInt32BigEndian(output, properties.Length);
                    foreach (var property in properties)
                    {
                        WriteFrame(output, Utf8(property.Name));
                        WriteCanonicalToken(
                            output,
                            property.Value,
                            path + "." + property.Name);
                    }
                    return;
                }
                case JTokenType.Array:
                {
                    WriteByte(output, (byte)'a');
                    var values = ((JArray)token).ToArray();
                    WriteInt32BigEndian(output, values.Length);
                    for (var index = 0; index < values.Length; index++)
                        WriteCanonicalToken(output, values[index], path + "[" + index + "]");
                    return;
                }
                case JTokenType.Integer:
                    WriteByte(output, (byte)'i');
                    WriteFrame(
                        output,
                        Utf8(Convert.ToString(
                            ((JValue)token).Value,
                            CultureInfo.InvariantCulture)));
                    return;
                case JTokenType.String:
                    WriteByte(output, (byte)'s');
                    WriteFrame(output, Utf8(token.Value<string>()));
                    return;
                case JTokenType.Boolean:
                    WriteByte(output, token.Value<bool>() ? (byte)'t' : (byte)'f');
                    return;
                case JTokenType.Null:
                    WriteByte(output, (byte)'n');
                    return;
                default:
                    throw new ArgumentException(
                        "Semantic stochastic action contains unsupported token "
                        + token.Type + " at " + path + ".");
            }
        }

        private static void WriteFrame(Stream output, byte[] value)
        {
            try
            {
                WriteInt32BigEndian(output, value.Length);
                output.Write(value, 0, value.Length);
            }
            finally
            {
                Wipe(value);
            }
        }

        private static void WriteByte(Stream output, byte value)
        {
            output.WriteByte(value);
        }

        private static void WriteInt32BigEndian(Stream output, int value)
        {
            var bytes = Int32BigEndian(value);
            try
            {
                output.Write(bytes, 0, bytes.Length);
            }
            finally
            {
                Wipe(bytes);
            }
        }

        private static void WriteInt32BigEndian(
            byte[] destination,
            ref int offset,
            int value)
        {
            destination[offset++] = unchecked((byte)(value >> 24));
            destination[offset++] = unchecked((byte)(value >> 16));
            destination[offset++] = unchecked((byte)(value >> 8));
            destination[offset++] = unchecked((byte)value);
        }

        private static void RequireKey(byte[] key, string name)
        {
            if (key == null) throw new ArgumentNullException(name);
            if (key.Length != KeyBytes)
                throw new ArgumentException("Lineage key must contain 32 bytes.", name);
        }

        private static void RequireSampleSetId(string value)
        {
            if (string.IsNullOrWhiteSpace(value))
                throw new ArgumentException(
                    "sampleSetId must be a non-empty controller coordinate.",
                    nameof(value));
            if (value.Length > 256)
                throw new ArgumentException(
                    "sampleSetId exceeds the 256-character limit.",
                    nameof(value));
            if (value.Any(character => character < 0x21 || character > 0x7e))
                throw new ArgumentException(
                    "sampleSetId must use visible ASCII without whitespace.",
                    nameof(value));
        }

        private static void EnsureSelfTest()
        {
            if (_selfTestComplete) return;
            lock (SelfTestLock)
            {
                if (_selfTestComplete) return;

                // RFC 5869 test case 1.  Running once before the first secret is
                // accepted catches a broken HMAC/HKDF runtime or accidental rewrite.
                var inputKey = Hex(
                    "0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b");
                var salt = Hex("000102030405060708090a0b0c");
                var info = Hex("f0f1f2f3f4f5f6f7f8f9");
                var expected = Hex(
                    "3cb25f25faacd57a90434f64d0362f2a"
                    + "2d2d0a90cf1a5a4c5db02d56ecc4c5bf"
                    + "34007208d5b887185865");
                byte[] pseudoRandomKey = null;
                byte[] actual = null;
                try
                {
                    pseudoRandomKey = HmacSha256(salt, inputKey);
                    actual = HkdfExpandSha256(
                        pseudoRandomKey,
                        info,
                        expected.Length);
                    if (!FixedTimeEquals(actual, expected))
                        throw new CryptographicException("HKDF-SHA-256 self-test failed.");
                    _selfTestComplete = true;
                }
                finally
                {
                    Wipe(inputKey);
                    Wipe(salt);
                    Wipe(info);
                    Wipe(expected);
                    Wipe(pseudoRandomKey);
                    Wipe(actual);
                }
            }
        }

        private static bool FixedTimeEquals(byte[] left, byte[] right)
        {
            if (left == null || right == null) return false;
            var difference = left.Length ^ right.Length;
            var count = Math.Min(left.Length, right.Length);
            for (var index = 0; index < count; index++)
                difference |= left[index] ^ right[index];
            return difference == 0;
        }

        private static byte[] Hex(string value)
        {
            if (value == null || value.Length % 2 != 0)
                throw new ArgumentException("Hex input has invalid length.", nameof(value));
            var result = new byte[value.Length / 2];
            for (var index = 0; index < result.Length; index++)
            {
                result[index] = byte.Parse(
                    value.Substring(index * 2, 2),
                    NumberStyles.AllowHexSpecifier,
                    CultureInfo.InvariantCulture);
            }
            return result;
        }
    }

    /// <summary>
    /// Disposable unpublished sample material.  Taking a field transfers cleanup
    /// responsibility to the caller; disposing wipes everything still retained.
    /// </summary>
    internal sealed class FairStochasticDerivedMaterial : IDisposable
    {
        private byte[] _nodeKey;
        private byte[] _unityMaterial;
        private byte[] _instanceSeedMaterial;
        private bool _disposed;

        internal FairStochasticDerivedMaterial(
            byte[] nodeKey,
            byte[] unityMaterial,
            byte[] instanceSeedMaterial)
        {
            if (nodeKey == null || nodeKey.Length != FairStochasticPrf.KeyBytes)
                throw new ArgumentException("Invalid node key.", nameof(nodeKey));
            if (unityMaterial == null || unityMaterial.Length != FairStochasticPrf.KeyBytes)
                throw new ArgumentException("Invalid Unity material.", nameof(unityMaterial));
            if (instanceSeedMaterial == null
                || instanceSeedMaterial.Length != FairStochasticPrf.KeyBytes)
            {
                throw new ArgumentException(
                    "Invalid InstanceRandomSeed material.",
                    nameof(instanceSeedMaterial));
            }
            _nodeKey = nodeKey;
            _unityMaterial = unityMaterial;
            _instanceSeedMaterial = instanceSeedMaterial;
        }

        internal byte[] TakeNodeKey() => Take(ref _nodeKey);
        internal byte[] TakeUnityMaterial() => Take(ref _unityMaterial);
        internal byte[] TakeInstanceSeedMaterial() => Take(ref _instanceSeedMaterial);

        private byte[] Take(ref byte[] value)
        {
            if (_disposed) throw new ObjectDisposedException(GetType().FullName);
            if (value == null)
                throw new InvalidOperationException("Derived material was already transferred.");
            var result = value;
            value = null;
            return result;
        }

        public void Dispose()
        {
            if (_disposed) return;
            _disposed = true;
            FairStochasticPrf.Wipe(_nodeKey);
            FairStochasticPrf.Wipe(_unityMaterial);
            FairStochasticPrf.Wipe(_instanceSeedMaterial);
            _nodeKey = null;
            _unityMaterial = null;
            _instanceSeedMaterial = null;
        }
    }
}
