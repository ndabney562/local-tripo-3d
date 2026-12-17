import Foundation

/// Lightweight Swift 6 async client for LocalTripo3D's localhost HTTP queue (port 7865).
/// Drop into HiveWorld or Hive.Kit to request local .glb/.usdz 3D assets with zero API cost.
public struct LocalTripo3DClient: Sendable {
    public let baseURL: URL

    public init(host: String = "127.0.0.1", port: Int = 7865) {
        var components = URLComponents()
        components.scheme = "http"
        components.host = host
        components.port = port
        self.baseURL = components.url!
    }

    public struct JobSubmission: Codable, Sendable {
        public let job_id: String
        public let status: String
    }

    public struct GenerationResult: Codable, Sendable {
        public let glb_path: String?
        public let concept_png_path: String?
        public let bytes: Int?
        public let texture: Bool?
    }

    public struct JobStatus: Codable, Sendable {
        public let job_id: String
        public let kind: String
        public let status: String
        public let error: String?
        public let result: GenerationResult?
    }

    public func submitTextTo3D(
        prompt: String,
        name: String = "hivemate_prop",
        texture: Bool = true,
        octreeResolution: Int = 256,
        pushToBlender: Bool = false
    ) async throws -> JobSubmission {
        let body: [String: Any] = [
            "prompt": prompt,
            "name": name,
            "texture": texture,
            "octree_resolution": octreeResolution,
            "push_to_blender": pushToBlender,
        ]
        return try await postJSON(path: "/api/v1/generate", body: body)
    }

    public func submitImageTo3D(
        imagePath: String,
        name: String = "hivemate_prop",
        texture: Bool = true,
        octreeResolution: Int = 256,
        pushToBlender: Bool = false
    ) async throws -> JobSubmission {
        let body: [String: Any] = [
            "image_path": imagePath,
            "name": name,
            "texture": texture,
            "octree_resolution": octreeResolution,
            "push_to_blender": pushToBlender,
        ]
        return try await postJSON(path: "/api/v1/generate", body: body)
    }

    public func pollJob(id: String, intervalSeconds: Double = 2.0) async throws -> JobStatus {
        let url = baseURL.appendingPathComponent("api/v1/jobs/\(id)")
        while true {
            let (data, _) = try await URLSession.shared.data(from: url)
            let status = try JSONDecoder().decode(JobStatus.self, from: data)
            if status.status == "completed" || status.status == "failed" {
                return status
            }
            try await Task.sleep(nanoseconds: UInt64(intervalSeconds * 1_000_000_000))
        }
    }

    private func postJSON<T: Decodable>(path: String, body: [String: Any]) async throws -> T {
        var req = URLRequest(url: baseURL.appendingPathComponent(path.trimmingCharacters(in: CharacterSet(charactersIn: "/"))))
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try JSONSerialization.data(withJSONObject: body)
        let (data, _) = try await URLSession.shared.data(for: req)
        return try JSONDecoder().decode(T.self, from: data)
    }
}
